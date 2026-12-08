"""Rule-based (zero-AI) application assistant with a human in the loop.

* Fields are answered only from profile.json (`personal`, `answers`, `qa_rules`).
* Unknown required questions are asked in the terminal; answers can be saved
  back to profile.json as new regex rules for future runs.
* CAPTCHAs / login walls are never bypassed: the run pauses for the user.
* With confirm_before_submit (default) nothing is submitted until the user
  confirms in the terminal.

Live-site note: Naukri's #apply-button is verified; LinkedIn Easy Apply and
Greenhouse/Lever/Ashby form handling use accessible roles/labels and generic
form fields, and every uncertain step falls back to a manual pause.
"""

import asyncio
import json
import random
import re
from pathlib import Path

from core.browser import AccessRestricted, check_access, has_captcha, pause_for_user, wait_until_clear
from core.storage import set_apply_status

BASE_DIR = Path(__file__).resolve().parent.parent
PROFILE_FILE = BASE_DIR / "profile.json"

FIELD_SELECTOR = (
    "input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=image]), "
    "textarea, select"
)

# Collect visible form fields with their question text in one round trip.
_FIELDS_JS = r"""
els => els.map((el, index) => {
    const clean = s => (s || "").replace(/\s+/g, " ").trim();
    const visible = !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
                    || el.type === "file";
    let label = "";
    if (el.type === "radio" || el.type === "checkbox") {
        const group = el.closest("fieldset, [role=radiogroup], [role=group]");
        const legend = group && group.querySelector("legend, [class*=label], [class*=title]");
        label = clean(legend ? legend.innerText : "");
    }
    if (!label && el.labels && el.labels.length) label = clean(Array.from(el.labels).map(l => l.innerText).join(" "));
    if (!label) label = clean(el.getAttribute("aria-label"));
    if (!label && el.getAttribute("aria-labelledby")) {
        label = clean(el.getAttribute("aria-labelledby").split(/\s+/)
            .map(id => document.getElementById(id)).filter(Boolean).map(n => n.innerText).join(" "));
    }
    if (!label) label = clean(el.getAttribute("placeholder") || el.getAttribute("name"));
    const optionLabel = el.labels && el.labels.length ? clean(el.labels[0].innerText) : clean(el.value);
    return {
        index, visible, label, optionLabel,
        tag: el.tagName.toLowerCase(), type: (el.type || "").toLowerCase(), name: el.name || "",
        required: el.required || el.getAttribute("aria-required") === "true" || /\*\s*$/.test(label),
        value: el.tagName === "SELECT" ? (el.selectedIndex > 0 ? el.value : "") : (el.value || ""),
        checked: !!el.checked,
        options: el.tagName === "SELECT" ? Array.from(el.options).map(o => clean(o.text)) : [],
    };
})
"""


# ============================================================
# PROFILE + RULES
# ============================================================

def load_profile(path=PROFILE_FILE):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def save_rule(pattern, answer, path=PROFILE_FILE):
    """Append a {pattern, answer} rule to profile.json (before the generic rules)."""
    profile = load_profile(path)
    profile["qa_rules"].insert(0, {"pattern": pattern, "answer": answer})
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(profile, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def profile_facts(profile):
    return {**profile.get("personal", {}), **profile.get("answers", {})}


def is_placeholder(value):
    return not str(value).strip() or str(value).strip().upper().startswith("TODO")


def answer_for(question, profile):
    """First matching qa_rule answer for a question, or None (also None for TODO values)."""
    facts = profile_facts(profile)
    for rule in profile.get("qa_rules", []):
        if re.search(rule["pattern"], question or "", re.IGNORECASE):
            try:
                answer = rule["answer"].format(**facts)
            except (KeyError, IndexError):
                print(f"  rule {rule['pattern']!r} uses an unknown placeholder; ignoring it")
                continue
            return None if is_placeholder(answer) else answer
    return None


def clean_question(label):
    return re.sub(r"\s*\*\s*$|\s*\(required\)\s*$", "", label or "", flags=re.IGNORECASE).strip()


def question_to_pattern(question):
    """Regex for a learned question: escaped text, flexible whitespace."""
    return re.sub(r"(\\ )+", r"\\s+", re.escape(clean_question(question).lower()))


def pick_option(options, answer):
    """Choose the option text that best matches an answer (exact, then contains)."""
    answer_l = answer.strip().lower()
    for option in options:
        if option.strip().lower() == answer_l:
            return option
    for option in options:
        if answer_l and (answer_l in option.lower() or option.strip().lower() in answer_l) and option.strip():
            return option
    return None


# ============================================================
# FORM FILLING
# ============================================================

async def read_fields(root):
    """Visible fields under `root` (page, locator or frame locator)."""
    fields = await root.locator(FIELD_SELECTOR).evaluate_all(_FIELDS_JS)
    return [f for f in fields if f["visible"]]


async def fill_field(root, field, answer, group=None):
    """Put `answer` into one field. Returns True if something was filled/selected."""
    element = root.locator(FIELD_SELECTOR).nth(field["index"])
    if field["tag"] == "select":
        option = pick_option(field["options"], answer)
        if option:
            await element.select_option(label=option)
        return bool(option)
    if field["type"] == "radio":
        for item in group or [field]:
            if pick_option([item["optionLabel"]], answer):
                await root.locator(FIELD_SELECTOR).nth(item["index"]).check()
                return True
        return False
    if field["type"] == "checkbox":
        if answer.strip().lower() in ("yes", "y", "true", "1", "agree", "i agree"):
            await element.check()
            return True
        return False
    await element.fill(answer)
    return True


def group_fields(fields):
    """Turn fields into 'questions': one per input, one per radio group (by name)."""
    questions, radio_groups = [], {}
    for field in fields:
        if field["type"] == "radio":
            key = field["name"] or field["label"]
            if key not in radio_groups:
                radio_groups[key] = []
                questions.append(("radio", radio_groups[key]))
            radio_groups[key].append(field)
        else:
            questions.append(("single", [field]))
    return questions


def is_answered(kind, items):
    if kind == "radio":
        return any(item["checked"] for item in items)
    field = items[0]
    return field["checked"] if field["type"] == "checkbox" else bool(field["value"].strip())


async def ask_user(root, kind, items, profile_path):
    """Prompt in the terminal for an unknown question; optionally save it as a rule."""
    field = items[0]
    question = clean_question(field["label"]) or field["name"] or "(unlabelled field)"
    choices = [i["optionLabel"] for i in items] if kind == "radio" else field["options"]
    print(f"\n  UNKNOWN QUESTION: {question}")
    if choices:
        print(f"  Options: {' | '.join(c for c in choices if c)}")
    answer = input("  Enter answer (or 'skip'): ").strip()
    if not answer or answer.lower() == "skip":
        return False
    filled = await fill_field(root, field, answer, items)
    if not filled:
        print("  Could not match that answer to the field; please fill it in the browser.")
        return False
    if input("  Save this answer for future forms? [y/N]: ").strip().lower() == "y":
        save_rule(question_to_pattern(question), answer, profile_path)
        print("  Saved to profile.json")
    return True


async def fill_form(root, profile, resume_path, profile_path=PROFILE_FILE, interactive=True):
    """Fill every visible field we have a rule for. Returns labels still unanswered (required)."""
    unanswered = []
    for kind, items in group_fields(await read_fields(root)):
        field = items[0]
        if is_answered(kind, items):
            continue
        if field["type"] == "file":
            if re.search(r"cover|photo|picture|image|transcript|certificate", field["label"], re.IGNORECASE):
                continue
            await root.locator(FIELD_SELECTOR).nth(field["index"]).set_input_files(str(resume_path))
            print(f"  uploaded resume -> {field['label'] or 'file input'}")
            continue
        answer = answer_for(clean_question(field["label"]), profile)
        if answer and await fill_field(root, field, answer, items):
            print(f"  filled: {clean_question(field['label'])[:60]} = {answer[:40]}")
            continue
        if not field["required"]:
            continue
        if interactive and await ask_user(root, kind, items, profile_path):
            profile.update(load_profile(profile_path))
            continue
        unanswered.append(clean_question(field["label"]) or field["name"])
    return unanswered


# ============================================================
# SUBMIT / CONFIRM
# ============================================================

def ask_outcome(prompt="Did the application go through?"):
    """Ask the user for the final status. Returns (status, note)."""
    while True:
        choice = input(f"  {prompt} [a]pplied / [s]kip / [f]ailed: ").strip().lower()
        if choice in ("a", "applied"):
            return "APPLIED", "Confirmed by user"
        if choice in ("s", "skip", ""):
            return "SKIPPED", "Skipped by user"
        if choice in ("f", "failed"):
            return "FAILED", input("  Short note on what failed: ").strip() or "Marked failed by user"


async def submit_or_confirm(page, submit_button, settings):
    """Click submit (auto mode) or let the user review first. Returns (status, note)."""
    if await has_captcha(page):
        pause_for_user("CAPTCHA on the form. Solve it in the browser (do not submit yet).")
    if settings["confirm_before_submit"]:
        print("\n  Form is filled. Review it in the browser.")
        choice = input("  [c] let me click Submit now / [m] I'll submit manually / [s] skip: ").strip().lower()
        if choice == "s":
            return "SKIPPED", "Skipped by user at review"
        if choice != "c":
            input("  Submit in the browser, then press ENTER here...")
            return ask_outcome()
    if submit_button is None or await submit_button.count() == 0:
        pause_for_user("Submit button not found. Submit manually in the browser.")
        return ask_outcome()
    await submit_button.first.click()
    await page.wait_for_timeout(4000)
    if await has_captcha(page):
        pause_for_user("CAPTCHA appeared after submit. Solve it in the browser.")
    return ask_outcome("Did the submission succeed?")


def resolve_unanswered(unanswered):
    if unanswered:
        pause_for_user("Required fields still empty: " + "; ".join(unanswered[:6])
                       + ". Fill them in the browser.")


# ============================================================
# PLATFORM FLOWS
# ============================================================

async def apply_naukri(page, job, profile, settings):
    """Naukri: verified #apply-button; recruiter questions / external sites go to the user."""
    await page.goto(job["job_url"], wait_until="domcontentloaded")
    await page.wait_for_timeout(3000)
    await check_access(page, "Naukri")
    button = page.locator("#apply-button")
    if await button.count() == 0:
        external = page.get_by_role("button", name=re.compile(r"company site", re.IGNORECASE))
        if await external.count():
            return "SKIPPED", "External apply (company site)"
        if await page.get_by_text(re.compile(r"^\s*applied\s*$", re.IGNORECASE)).count():
            return "APPLIED", "Already applied on Naukri"
        return "SKIPPED", "No Apply button found"
    label = (await button.first.inner_text()).strip().lower()
    if "login" in label or "register" in label:
        pause_for_user("Sign in to Naukri in the browser (OTP/CAPTCHA yourself).")
        await page.reload(wait_until="domcontentloaded")
    if settings["confirm_before_submit"]:
        if input("  Click Naukri 'Apply' for this job? [y/N]: ").strip().lower() != "y":
            return "SKIPPED", "Declined at confirm"
    await button.first.click()
    await page.wait_for_timeout(4000)
    body = (await page.locator("body").inner_text()).lower()
    button_text = (await button.first.inner_text()).strip().lower() if await button.count() else ""
    if "successfully applied" in body or button_text == "applied":
        return "APPLIED", "Naukri 1-click apply"
    pause_for_user("Naukri shows follow-up questions or a redirect. Complete them in the browser.")
    return ask_outcome()


async def apply_linkedin(page, job, profile, settings):
    """LinkedIn Easy Apply: walk the modal steps, filling known fields."""
    await page.goto(job["job_url"], wait_until="domcontentloaded")
    await page.wait_for_timeout(3000)
    await check_access(page, "LinkedIn")
    easy = page.get_by_role("button", name=re.compile(r"easy apply", re.IGNORECASE))
    if await easy.count() == 0:
        return "SKIPPED", "No Easy Apply (external application)"
    await easy.first.click()
    await page.wait_for_timeout(2000)
    modal = page.locator('[role="dialog"]').last
    next_name = re.compile(r"continue to next step|review your application|^\s*(next|review)\s*$", re.IGNORECASE)
    for _ in range(12):
        if await has_captcha(page):
            pause_for_user("CAPTCHA in Easy Apply. Solve it in the browser.")
        resolve_unanswered(await fill_form(modal, profile, settings["resume_path"]))
        submit = modal.get_by_role("button", name=re.compile(r"submit application", re.IGNORECASE))
        if await submit.count():
            return await submit_or_confirm(page, submit, settings)
        step = modal.get_by_role("button", name=next_name)
        if await step.count() == 0:
            pause_for_user("Could not find Next/Review/Submit. Continue manually in the browser.")
            return ask_outcome()
        await step.first.click()
        await page.wait_for_timeout(2000)
    pause_for_user("Easy Apply has too many steps. Finish manually in the browser.")
    return ask_outcome()


def ats_form_url(job):
    url = job["job_url"].rstrip("/")
    if job["source"] == "lever":
        return url + "/apply"
    if job["source"] == "ashby":
        return url + "/application"
    return job["job_url"]


async def apply_ats_form(page, job, profile, settings):
    """Greenhouse / Lever / Ashby: fill standard fields + resume, then confirm submit."""
    await page.goto(ats_form_url(job), wait_until="domcontentloaded")
    await page.wait_for_timeout(4000)
    root = page
    if await page.locator("#grnhse_iframe").count():          # Greenhouse embedded on company site
        root = page.frame_locator("#grnhse_iframe")
    if await has_captcha(page):
        pause_for_user("CAPTCHA on the application page. Solve it in the browser.")
    resolve_unanswered(await fill_form(root, profile, settings["resume_path"]))
    submit = root.get_by_role("button", name=re.compile(r"submit( application)?", re.IGNORECASE))
    return await submit_or_confirm(page, submit, settings)


HANDLERS = {
    "naukri": apply_naukri,
    "linkedin": apply_linkedin,
    "greenhouse": apply_ats_form,
    "lever": apply_ats_form,
    "ashby": apply_ats_form,
}


# ============================================================
# RUN LOOP
# ============================================================

def build_settings(profile, auto_submit=False):
    apply_cfg = profile.get("apply", {})
    resume = BASE_DIR / profile["personal"]["resume_path"]
    if not resume.exists():
        raise FileNotFoundError(f"Resume not found: {resume}")
    return {
        "confirm_before_submit": apply_cfg.get("confirm_before_submit", True) and not auto_submit,
        "delay": (apply_cfg.get("delay_min_seconds", 5), apply_cfg.get("delay_max_seconds", 12)),
        "resume_path": resume,
    }


async def apply_one(page, conn, job, profile, settings):
    """Run the platform handler for one job and record the outcome."""
    handler = HANDLERS.get(job["source"])
    if handler is None:
        set_apply_status(conn, job["id"], "SKIPPED", f"No apply handler for {job['source']}")
        return "SKIPPED"
    for attempt in (1, 2):
        try:
            status, note = await handler(page, job, profile, settings)
            break
        except AccessRestricted as error:
            await wait_until_clear(page, job["source"], error)
            status, note = "FAILED", f"Access restricted: {error}"
        except Exception as error:  # noqa: BLE001 - recorded as FAILED with the reason
            print(f"  [{job['source']}] apply error for job {job['id']}: {error}")
            status, note = "FAILED", f"{type(error).__name__}: {str(error)[:200]}"
            break
    set_apply_status(conn, job["id"], status, note)
    print(f"  -> {status}: {note}")
    return status


async def run(page, conn, jobs, profile, auto_submit=False):
    """Apply to each job in order with human-like pauses. Returns {status: count}."""
    settings = build_settings(profile, auto_submit)
    summary = {}
    for number, job in enumerate(jobs, 1):
        print(f"\n=== [{number}/{len(jobs)}] {job['source']} | {job['title']} | {job['company']} "
              f"| {job['match_score']}% ===\n    {job['job_url']}")
        status = await apply_one(page, conn, job, profile, settings)
        summary[status] = summary.get(status, 0) + 1
        if number < len(jobs):
            await asyncio.sleep(random.uniform(*settings["delay"]))
    return summary
