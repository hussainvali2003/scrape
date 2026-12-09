"""Fast split-pane LinkedIn scraper.

Verified against live LinkedIn (signed in) on 2026-12-08:
  * job card: div[role=button][componentkey="job-card-component-ref-<jobId>"]
    -> title (p > span[aria-hidden]), company, location, "Posted X ago", "Easy Apply"
  * clicking a card updates ?currentJobId=<jobId> and the right pane in place
  * right pane: a[aria-label^="Company,"], heading "About the job"
  * pagination: button[data-testid="pagination-controls-next-button-visible"]
  * LinkedIn's current UI redirects /jobs/search/ to /jobs/search-results/ and keeps
    f_TPR (date) but drops f_E (experience level); the title + JD filters cover that.

Flow per results page: read every card in one evaluate call (zero clicks), skip
mismatched titles and job ids already in jobs.db, click the rest one by one in
the split pane (no page reload per job), then move to the next page.
"""

import re
from urllib.parse import quote, urlparse, parse_qs

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from core.browser import AccessRestricted, StopRequested, check_access, open_url
from core.matcher import DEFAULT_RULES, evaluate_job, title_skip_reason
from scrapers import ScrapeContext, SearchOptions, human_pause, report_result
from scrapers.boolean_search import job_query_plan

SITE = "LinkedIn"
LOGIN_URL = "https://www.linkedin.com/login"
SESSION_COOKIE = "li_at"          # LinkedIn's auth cookie: present only while signed in
AUTH_URL_MARKERS = ("/login", "/checkpoint", "/uas/", "authwall", "challenge", "signup")
CARD = 'div[role="button"][componentkey^="job-card-component-ref-"]'
PAGINATION_LIST = 'ul[data-testid="pagination-controls-list"]'
NEXT_BUTTON = 'button[data-testid="pagination-controls-next-button-visible"]'
COMPANY_LINK = 'a[aria-label^="Company,"]'
MAX_PAGES = 4
WORK_MODES = {"onsite": "1", "remote": "2", "hybrid": "3"}     # LinkedIn f_WT values

_CARDS_JS = r"""
cards => cards.map(card => {
    const id = card.getAttribute("componentkey").replace("job-card-component-ref-", "");
    const ps = Array.from(card.querySelectorAll("p"));
    const titleP = ps.find(p => p.querySelector(':scope > span[aria-hidden="true"]')
                               && !/^\s*posted/i.test(p.textContent));
    const title = titleP ? titleP.querySelector(':scope > span[aria-hidden="true"]').textContent.trim() : "";
    const rest = titleP ? ps.slice(ps.indexOf(titleP) + 1).map(p => p.textContent.trim()).filter(Boolean) : [];
    const posted = Array.from(card.querySelectorAll("span")).find(s => /^posted\b/i.test(s.textContent.trim()));
    return {
        id, title,
        company: rest[0] || "",
        location: rest[1] || "",
        posted_text: posted ? posted.textContent.trim().replace(/^posted\s+/i, "") : "",
        easy_apply: /\bEasy Apply\b/.test(card.textContent),
    };
})
"""


def search_url(query, opts):
    """LinkedIn search URL: date (f_TPR), Most Recent first (sortBy=DD), optional work mode
    (f_WT) and, for up to 3 years' experience, the entry/associate level filter (f_E=2,3)."""
    url = (f"https://www.linkedin.com/jobs/search/?keywords={quote(query)}"
           f"&location={quote(opts.location)}&f_TPR=r{max(1, opts.days) * 86400}&sortBy=DD")
    exp = getattr(opts, "exp", None)
    if exp is None or exp <= 3:
        url += "&f_E=2%2C3"
    work_mode = WORK_MODES.get((getattr(opts, "work_mode", "") or "").lower())
    return url + (f"&f_WT={work_mode}" if work_mode else "")


def build_boolean_job_queries(queries, opts, rules):
    """Plain target titles -> batched LinkedIn Boolean queries (max 4 titles each, see boolean_search)."""
    return [query for query, _, _ in job_query_plan(queries, opts, rules)]


def search_plan(queries, opts, rules):
    """[(query, fallback queries, label)]: Boolean batches, or the plain titles when Boolean is off."""
    if not getattr(opts, "use_boolean", True):
        return [(q, [], q) for q in queries]
    plan = job_query_plan(queries, opts or SearchOptions(), rules or DEFAULT_RULES)
    return [(query, fallbacks, " / ".join(titles)) for query, fallbacks, titles in plan]


def job_view_url(job_id):
    return f"https://www.linkedin.com/jobs/view/{job_id}/"


def canonical_job_url(url):
    """Search URL with ?currentJobId=123 (or /jobs/view/123) -> https://www.linkedin.com/jobs/view/123/."""
    job_id = (parse_qs(urlparse(url).query).get("currentJobId") or [None])[0]
    if not job_id:
        match = re.search(r"/jobs/view/(\d+)", url)
        job_id = match.group(1) if match else None
    return job_view_url(job_id) if job_id else url


def card_skip_reason(ctx, card):
    """Why a card can be skipped without clicking (None = open it). No DB query: uses ctx.seen."""
    if not card["id"] or not card["title"]:
        return "unreadable card"
    reason = title_skip_reason(card["title"], ctx.opts.allow_intern, ctx.rules)
    if reason:
        return reason
    if ctx.seen.seen(job_url=job_view_url(card["id"]), title=card["title"], company=card["company"]):
        return "already seen"
    return None


# ============================================================
# SESSION + PAGE HELPERS
# ============================================================

def is_auth_url(url):
    """True for LinkedIn sign-in / checkpoint / authwall / challenge pages."""
    return any(marker in (url or "").lower() for marker in AUTH_URL_MARKERS)


def has_session_cookie(cookies):
    """True if a non-empty li_at cookie is present (the signed-out jobs page has none)."""
    return any(c.get("name") == SESSION_COOKIE and c.get("value") for c in cookies or [])


async def is_signed_in(page):
    """Really signed in: li_at cookie AND not sitting on a login / checkpoint / authwall page.

    The signed-out /jobs/search/ page has no "/login" in its URL, so the URL alone proves nothing.
    """
    if is_auth_url(page.url):
        return False
    return has_session_cookie(await page.context.cookies("https://www.linkedin.com"))


async def ensure_signed_in(page, ctx):
    """Make sure the browser is signed in to LinkedIn; if not, show the login page and wait.

    The UI banner stays up (and the run waits) until sign-in AND any verification are done.
    """
    if await is_signed_in(page):
        return
    if not is_auth_url(page.url):          # show the sign-in screen right away
        await open_url(page, LOGIN_URL)
    await ctx.emit("progress", f"[{SITE}] not signed in: waiting for you to sign in")
    await ctx.wait_for_user(page, SITE, "sign in to LinkedIn in the browser window "
                            "(complete any verification yourself)", lambda: is_signed_in(page))
    print(f"[{SITE}] signed in, continuing")


async def open_search(page, url, ctx):
    """Open a results URL; if LinkedIn sends us to a login/authwall page, sign in and retry."""
    await open_url(page, url)
    if is_auth_url(page.url) or not await is_signed_in(page):
        await ensure_signed_in(page, ctx)
        await open_url(page, url)
    await check_access(page, SITE)


async def read_cards(page):
    try:
        await page.locator(CARD).first.wait_for(state="visible", timeout=15000)
    except PlaywrightTimeoutError:
        return []
    await page.locator(CARD).last.scroll_into_view_if_needed()   # make sure the list is rendered
    cards = await page.locator(CARD).evaluate_all(_CARDS_JS)
    unique = {}
    for card in cards:
        unique.setdefault(card["id"], card)
    return list(unique.values())


async def go_to_next_page(page, current_page):
    """Click 'next'; returns False at the end of the listings."""
    button = page.locator(NEXT_BUTTON)
    if await button.count() == 0 or not await button.is_visible() or not await button.is_enabled():
        return False
    if await button.get_attribute("aria-disabled") == "true":
        return False
    await button.scroll_into_view_if_needed()
    await button.click()
    try:
        await page.locator(
            f'{PAGINATION_LIST} button[aria-label="Page {current_page + 1}"][aria-current="true"]'
        ).wait_for(state="visible", timeout=15000)
    except PlaywrightTimeoutError:
        return False
    await page.wait_for_timeout(1000)
    await check_access(page, SITE)
    return True


# ============================================================
# RIGHT-PANE EXTRACTION
# ============================================================

async def get_job_description(page):
    """'About the job' text from the job detail pane."""
    heading = page.get_by_role("heading", name="About the job")
    await heading.wait_for(state="visible", timeout=15000)
    about = heading.locator("xpath=../..")
    expandable = about.locator('[data-testid="expandable-text-box"]')
    has_expandable = await expandable.count() > 0
    target = expandable.first if has_expandable else about
    for more in (about.get_by_text("more", exact=True), about.locator('[data-testid="expandable-text-button"]')):
        if await more.count() > 0:
            await more.first.click()
            await page.wait_for_timeout(300)
            break
    description = (await target.inner_text()).strip()
    if not has_expandable:
        description = re.sub(r"^About the job\s*", "", description, count=1, flags=re.IGNORECASE)
    return description


async def open_card(page, card):
    """Click a card and wait until the right pane shows THIS job."""
    locator = page.locator(f'div[role="button"][componentkey="job-card-component-ref-{card["id"]}"]').first
    await locator.scroll_into_view_if_needed()
    await locator.click()
    await page.wait_for_function("id => location.href.includes('currentJobId=' + id)",
                                 arg=card["id"], timeout=10000)
    if card["company"]:
        try:   # the pane re-renders shortly after the URL changes
            await page.locator(COMPANY_LINK).filter(has_text=card["company"]).first.wait_for(timeout=5000)
        except PlaywrightTimeoutError:
            await page.wait_for_timeout(1000)
    await check_access(page, SITE)


async def scrape_card(page, card, query, ctx):
    """Open one card in the split pane and return the evaluated job dict."""
    await open_card(page, card)
    job = {
        "source": "linkedin",
        "title": card["title"],
        "company": card["company"],
        "location": card["location"],
        "job_url": job_view_url(card["id"]),
        "search_query": query,
        "posted_text": card["posted_text"],
        "apply_type": "Easy Apply" if card["easy_apply"] else "External",
        "description": await get_job_description(page),
    }
    return evaluate_job(job, ctx.opts.exp, ctx.rules)


# ============================================================
# QUERY LOOP
# ============================================================

async def scrape_query(page, ctx, query, limit, label=None, stats=None):
    """Scrape one query until `limit` relevant new jobs are saved. Returns that count.

    label: what to store as the job's search_query (the plain titles of a Boolean batch).
    stats: optional dict, gets "first_page_cards" (0 -> the caller may try simpler queries).
    """
    url = search_url(query, ctx.opts)
    await open_search(page, url, ctx)
    saved = 0
    for page_number in range(1, MAX_PAGES + 1):
        cards = await read_cards(page)
        if page_number == 1 and stats is not None:
            stats["first_page_cards"] = len(cards)
        todo = []
        for card in cards:
            reason = card_skip_reason(ctx, card)
            if reason:
                print(f"  skip: {card['title'][:60]} [{reason}]")
            else:
                todo.append(card)
        print(f"[{SITE}] {label or query!r} page {page_number}: {len(cards)} cards, {len(todo)} to open")
        await ctx.emit("progress", f"[{SITE}] '{label or query}' page {page_number}: {len(cards)} cards, "
                                   f"{len(todo)} to open")

        for card in todo:
            if saved >= limit or ctx.stopped():
                return saved
            print(f"\n[{SITE}] {card['title']} | {card['company']} | {card['location']}")
            try:
                job = await scrape_card(page, card, (label or query)[:255], ctx)
            except AccessRestricted as error:
                if is_auth_url(page.url) or not await is_signed_in(page):   # signed out mid-run
                    await open_search(page, url, ctx)
                else:
                    await ctx.wait_until_clear(page, SITE, error)
                continue
            except Exception as error:  # noqa: BLE001 - logged, card skipped
                print(f"  [{SITE}] could not open job {card['id']}: {error}")
                if "/jobs/search" not in page.url:      # navigated away: recover the list
                    await open_search(page, url, ctx)
                continue
            saved_relevant = ctx.save(job)
            saved += saved_relevant
            await report_result(ctx, SITE, job, saved_relevant)
            await human_pause()

        if saved >= limit or ctx.stopped() or not await go_to_next_page(page, page_number):
            break
    return saved


async def scrape(page, ctx, queries, limit):
    """Scrape LinkedIn for every query. Returns relevant new jobs saved (<= limit)."""
    ctx = ctx or ScrapeContext()
    total = 0
    try:
        await ensure_signed_in(page, ctx)          # once, before any search
    except StopRequested:
        return 0
    except AccessRestricted:                       # nobody signed in within the wait time
        print(f"[{SITE}] not signed in: skipping LinkedIn for this run")
        await ctx.emit("action_cleared", f"[{SITE}] not signed in: skipped")
        await ctx.emit("error", f"[{SITE}] skipped: not signed in. Use Setup & Resume -> "
                                "Open Browser to Sign In, then search again.")
        return 0

    async def run_one(query, label, stats=None):
        """One query, errors contained. Returns (saved, stop_everything)."""
        try:
            return await scrape_query(page, ctx, query, limit - total, label, stats), False
        except StopRequested:
            return 0, True
        except AccessRestricted as error:
            if is_auth_url(page.url) or not await is_signed_in(page):
                await ensure_signed_in(page, ctx)
            else:
                await ctx.wait_until_clear(page, SITE, error)
        except Exception as error:  # noqa: BLE001 - one query failing must not stop the others
            print(f"[{SITE}] query {query!r} stopped with error: {error}")
            await ctx.emit("error", f"[{SITE}] query '{label}' stopped: {error}")
        return 0, False

    plan = search_plan(queries, getattr(ctx, "opts", None), getattr(ctx, "rules", None))
    for query, fallbacks, label in plan:
        if total >= limit or ctx.stopped():
            break
        if query != label:
            print(f"[{SITE}] Boolean search for {label}: {query}")
        stats = {}
        got, stop = await run_one(query, label, stats)
        total += got
        if stop:
            break
        fallbacks = [f for f in fallbacks if f != query]
        if stats.get("first_page_cards") == 0 and fallbacks:      # combined search found nothing
            print(f"[{SITE}] no results for the combined search: trying {len(fallbacks)} title(s) one by one")
            await ctx.emit("progress", f"[{SITE}] no results for '{label}' together: "
                                       f"searching {len(fallbacks)} title(s) one by one")
            for fallback in fallbacks:
                if total >= limit or ctx.stopped():
                    break
                got, stop = await run_one(fallback, fallback.replace('"', ""))
                total += got
                if stop:
                    break
            if stop:
                break
    print(f"[{SITE}] relevant new jobs: {total}")
    return total
