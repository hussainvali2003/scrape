"""Deterministic job matching: experience parsing, configurable title filters, skill scoring.

Every source is scored exactly the same way. No AI, only regular expressions.
Skills come from the uploaded resume (app_config "skills"); filters from app_config "filters".
"""

import re

MAX_EXPERIENCE_YEARS = 2

# Numbers above this are almost never a candidate requirement
# ("over 50 years of experience serving customers").
_MAX_PLAUSIBLE_YEARS = 25


# ============================================================
# EXPERIENCE CLASSIFICATION
# ============================================================

_FRESHER_PATTERNS = [
    r"\bfresher(s)?\b",
    r"\bno experience required\b",
    r"\bzero years? of experience\b",
    r"\b0 years? of experience\b",
    r"\bwithout prior experience\b",
    r"\bcampus hire\b",
    r"\bentry[- ]level\b",
    r"\bnew grad(?:uate)?s?\b",
    r"\brecent graduates?\b",
    r"\bgraduate (?:engineer )?trainee\b",
]

_YEAR_PATTERNS = [
    r"\b(\d+)\s*\+\s*years?\s+(?:of\s+)?(?:relevant\s+)?experience\b",          # 3+ years of experience
    r"\b(\d+)\s*-\s*(\d+)\s+years?\s+(?:of\s+)?(?:relevant\s+)?experience\b",  # 3-5 years of experience
    r"\b(\d+)\s+to\s+(\d+)\s+years?\s+(?:of\s+)?experience\b",                 # 3 to 5 years of experience
    r"\bminimum\s+of?\s*(\d+)\s+years?\s+(?:of\s+)?experience\b",              # minimum 3 years of experience
    r"\bat least\s+(\d+)\s+years?\s+(?:of\s+)?experience\b",                   # at least 3 years of experience
    r"\b(\d+)\s+years?\s+(?:of\s+)?experience\b",                              # 3 years (of) experience
    r"\b(\d+)\s*\+?\s*(?:-|to)\s*(\d+)\s*(?:years?|yrs?)\b",                   # 3-5 yrs / 3 to 5 years
    r"\b(\d+)\s*\+\s*(?:years?|yrs?)\b",                                       # 3+ yrs
]

_PREFERRED_WORDS = ("preferred", "preferably", "nice to have", "good to have", "desirable", "bonus")


def _normalize_dashes(text):
    return text.replace("–", "-").replace("—", "-").replace("−", "-")


def _find_requirements(text):
    """Return [{years, preferred, evidence}] for every experience mention in text."""
    found = []
    for section in re.split(r"[\n.;]", text):
        section = section.strip()
        if not section or not re.search(r"\bexp(?:erience[sd]?|\.)?\b", section):
            continue
        is_preferred = any(word in section for word in _PREFERRED_WORDS)
        claimed = []
        for pattern in _YEAR_PATTERNS:
            for match in re.finditer(pattern, section):
                # Prefer a complete range match over a number inside it.
                if any(match.start() < end and start < match.end() for start, end in claimed):
                    continue
                claimed.append(match.span())
                numbers = [int(v) for v in match.groups() if v is not None]
                if not numbers or min(numbers) > _MAX_PLAUSIBLE_YEARS:
                    continue
                # A range's lower bound is the minimum required experience.
                found.append({"years": min(numbers), "preferred": is_preferred, "evidence": section})
    return found


def classify_experience(description, max_years=MAX_EXPERIENCE_YEARS):
    """Classify a job description against the candidate's experience.

    Returns (decision, evidence) where decision is one of
    SCRAPE_ELIGIBLE, SKIP_EXPERIENCED, REVIEW_UNKNOWN.
    """
    text = _normalize_dashes((description or "").lower())

    for pattern in _FRESHER_PATTERNS:
        if re.search(pattern, text):
            return "SCRAPE_ELIGIBLE", "Explicit fresher requirement"

    found = _find_requirements(text)
    if not found:
        return "REVIEW_UNKNOWN", "No clear mandatory experience duration found"

    mandatory = [item for item in found if not item["preferred"]]
    if not mandatory:
        return "REVIEW_UNKNOWN", "Only preferred experience was mentioned"

    highest = max(item["years"] for item in mandatory)
    evidence = "; ".join(dict.fromkeys(item["evidence"] for item in mandatory))
    if highest <= max_years:
        return "SCRAPE_ELIGIBLE", evidence
    return "SKIP_EXPERIENCED", evidence


# ============================================================
# CONFIGURABLE RULES (title filters + weighted skills)
# ============================================================
# Every list below is the DEFAULT; the UI stores edited copies in app_config
# ("filters" and "skills") and scrapers build a MatchRules from them.
# Keywords may be plain words ("avp", "head of", ".net") or regular expressions.

DEFAULT_SKIP_TITLE_KEYWORDS = [
    "senior", "sr", "staff", "principal", "lead", "architect", "manager", "director",
    "head of", "vp", "avp", "vice president", "distinguished", "fellow",
    "iii", "iv", "sde 3", "sde 4", "engineer 3", "developer 3",
    "trainer", "faculty", "instructor", "tutor", "walk-in", "walk in", "walkin",
]

# Off-stack roles: skipped unless the title also names your own stack. Keywords that match
# one of YOUR skills are ignored automatically (a Python resume never filters "Python" titles).
DEFAULT_OFF_STACK_KEYWORDS = [
    ".net", "dot net", "dotnet", "c#", "python", "php", "ruby", "golang", "go developer", "ios", "android", "flutter",
    "qa", "sdet", "test", "testing", "data analyst", "data scientist", "machine learning",
    "ml engineer", "salesforce", "sap", "ui/ux", "designer", "mern", "mean", "wordpress",
    "node", "servicenow", "pega", "guidewire", "avaloq",
]

# Off-stack keywords that belong together: when your resume keeps one (e.g. a QA resume keeps
# "qa"), the rest of its family is kept too (so "SDET" / "Test Engineer" titles still show).
OFF_STACK_FAMILIES = [
    {"qa", "sdet", "test", "testing"},
    {".net", "dot net", "dotnet", "c#"},
    {"machine learning", "ml engineer", "data scientist"},
    {"node", "mern", "mean"},
    {"ui/ux", "designer"},
    {"ios", "android", "flutter"},
]

# Extra "this is my stack" title keywords. Your top two skills are always added automatically.
DEFAULT_STACK_TITLE_KEYWORDS = []
DEFAULT_IGNORED_GOOGLE_BOARDS = ["jobrapido", "jobleads", "bebee"]

# Neutral starter skills (name, regex, weight), used only until a resume is uploaded:
# uploading a resume replaces them with the skills found in it.
# Weight 3 = core, 2 = secondary, 1 = tool. The top two skills decide STRONG / GOOD fit.
STARTER_SKILLS = [
    ("REST APIs", r"\brest(?:ful)?\s*(?:apis?|services?)?\b|\bweb\s*services?\b", 3),
    ("SQL", r"\b(?:sql|mysql|postgres(?:ql)?|oracle)\b", 3),
    ("Microservices", r"\bmicroservices?\b", 2),
    ("Docker", r"\bdocker\b", 2),
    ("Cloud (AWS / Azure / GCP)", r"\b(?:aws|azure|gcp|google\s+cloud)\b", 2),
    ("Git", r"\bgit\b", 1),
    ("CI/CD", r"\bci\s*/\s*cd\b|\bjenkins\b|\bgithub\s+actions\b", 1),
    ("Agile / Scrum", r"\b(?:agile|scrum)\b", 1),
]
DEFAULT_SKILLS = [{"name": n, "pattern": p, "weight": w} for n, p, w in STARTER_SKILLS]

# A strong match hits ~18 weighted points (fewer if the skill list itself is small).
SCORE_BENCHMARK = 18

_REGEX_HINT = re.compile(r"\\[bswd]|\(\?|\[|\]|\|")


def keyword_pattern(keyword):
    """Plain keyword -> word-bounded regex ('head of' -> \\bhead\\s+of\\b); regexes pass through."""
    keyword = (keyword or "").strip()
    if _REGEX_HINT.search(keyword):
        return keyword
    body = r"\s+".join(re.escape(part) for part in keyword.lower().split())
    prefix = r"\b" if re.match(r"\w", keyword) else ""
    suffix = r"\b" if re.search(r"\w$", keyword) else ""
    return f"{prefix}{body}{suffix}"


def _compile(keywords):
    compiled = []
    for keyword in keywords or []:
        try:
            compiled.append((keyword, re.compile(keyword_pattern(keyword), re.IGNORECASE)))
        except re.error:
            print(f"  ignoring invalid filter keyword: {keyword!r}")
    return compiled


def _stem(word):
    return word[:5] if len(word) >= 5 else word


def _stem_match(keyword, skill_name):
    """'test' ~ 'Manual Testing', 'data analyst' ~ 'Data Analysis': every keyword word
    (stemmed) starts some word of the skill name."""
    words = re.findall(r"[a-z0-9#+.]+", keyword.lower())
    skill_words = re.findall(r"[a-z0-9#+.]+", skill_name.lower())
    return bool(words) and all(any(sw.startswith(_stem(w)) for sw in skill_words) for w in words)


class MatchRules:
    """Compiled, configurable filters + weighted skills used by every scraper."""

    def __init__(self, skip_title_keywords=None, off_stack_keywords=None, stack_title_keywords=None,
                 ignored_google_boards=None, skills=None, allow_intern=False, target_titles=None):
        self.allow_intern = allow_intern
        self.skip_title = _compile(DEFAULT_SKIP_TITLE_KEYWORDS if skip_title_keywords is None else skip_title_keywords)
        off_stack = _compile(DEFAULT_OFF_STACK_KEYWORDS if off_stack_keywords is None else off_stack_keywords)
        self.stack_title = _compile(DEFAULT_STACK_TITLE_KEYWORDS if stack_title_keywords is None
                                    else stack_title_keywords)
        boards = DEFAULT_IGNORED_GOOGLE_BOARDS if ignored_google_boards is None else ignored_google_boards
        self.ignored_google_boards = [b.strip().lower() for b in boards if b.strip()]
        self.skills = []
        for skill in DEFAULT_SKILLS if not skills else skills:
            pattern = skill.get("pattern") or keyword_pattern(skill["name"])
            try:
                self.skills.append((skill["name"], re.compile(pattern, re.IGNORECASE), int(skill.get("weight", 1))))
            except re.error:
                print(f"  ignoring invalid skill pattern for {skill['name']!r}")
        # Highest weights first (stable): core skills, then secondary ones fill any gap.
        ranked = [name for name, _, _ in sorted(self.skills, key=lambda s: -s[2])]
        self.primary = ranked[:1]         # e.g. Java
        self.secondary = ranked[1:3]      # e.g. Spring Boot, Microservices
        # Your own stack: titles naming your top two skills are never "off-stack",
        # and off-stack keywords matching any of your core/secondary skills are dropped.
        patterns = {name: regex for name, regex, _ in self.skills}
        self.stack_title += [(name, patterns[name]) for name in ranked[:2]]
        known = [(name, regex) for name, regex, weight in self.skills if weight >= 2]
        targets = [t for t in (target_titles or []) if isinstance(t, str) and t.strip()]
        self.off_stack = [(kw, rx) for kw, rx in off_stack
                          if not any(rx.search(name) or regex.search(kw) or _stem_match(kw, name)
                                     for name, regex in known)
                          and not any(rx.search(t) for t in targets)]
        kept = {kw.strip().lower() for kw, _ in off_stack} - {kw.strip().lower() for kw, _ in self.off_stack}
        family = set().union(*[f for f in OFF_STACK_FAMILIES if f & kept]) if kept else set()
        self.off_stack = [(kw, rx) for kw, rx in self.off_stack if kw.strip().lower() not in family]
        # Your own target titles are never excluded (e.g. "QA Lead" keeps "lead" titles).
        self.skip_title = [(kw, rx) for kw, rx in self.skip_title if not any(rx.search(t) for t in targets)]
        total_weight = sum(w for _, _, w in self.skills) or 1
        self.benchmark = min(SCORE_BENCHMARK, total_weight)

    @classmethod
    def from_config(cls, filters=None, skills=None, allow_intern=False, target_titles=None):
        filters = filters or {}
        return cls(filters.get("skip_title_keywords"), filters.get("off_stack_keywords"),
                   filters.get("stack_title_keywords"), filters.get("ignored_google_boards"),
                   skills, allow_intern, target_titles)

    def is_ignored_board(self, via):
        via = (via or "").lower()
        return any(board in via for board in self.ignored_google_boards)


DEFAULT_RULES = MatchRules()


# ============================================================
# TITLE PRE-FILTER
# ============================================================

_INTERN_PATTERN = r"\bintern(?:ship)?\b"


def title_skip_reason(title, allow_intern=False, rules=None):
    """Return a reason string if the title is obviously mismatched, else None."""
    rules = rules or DEFAULT_RULES
    allow_intern = allow_intern or rules.allow_intern
    text = title or ""
    for keyword, regex in rules.skip_title:
        if regex.search(text):
            return f"excluded title ({keyword})"
    if not allow_intern and re.search(_INTERN_PATTERN, text, re.IGNORECASE):
        return "internship title"
    if not any(regex.search(text) for _, regex in rules.stack_title):
        for keyword, regex in rules.off_stack:
            if regex.search(text):
                return f"off-stack title ({keyword})"
    return None


# ============================================================
# RESUME SKILL MATCHING
# ============================================================

def match_resume(title, description, rules=None):
    """Score a job against the configured skills.

    Returns (fit, match_score 0-100, matched_skills comma string).
    STRONG: primary skill + one of the next two core skills, score >= 50.
    GOOD:   primary or second core skill, score >= 30.
    """
    rules = rules or DEFAULT_RULES
    combined = f"{title}\n{description}"
    matched, raw_score = [], 0
    for name, regex, weight in rules.skills:
        if regex.search(combined):
            matched.append(name)
            raw_score += weight

    match_score = min(100, round((raw_score / rules.benchmark) * 100))
    has_primary = any(name in matched for name in rules.primary)
    has_secondary = any(name in matched for name in rules.secondary)
    has_second_core = any(name in matched for name in rules.secondary[:1])

    if has_primary and has_secondary and match_score >= 50:
        fit = "STRONG_MATCH"
    elif (has_primary or has_second_core) and match_score >= 30:
        fit = "GOOD_MATCH"
    elif match_score >= 20:
        fit = "PARTIAL_MATCH"
    else:
        fit = "LOW_MATCH"
    return fit, match_score, ", ".join(matched)


# ============================================================
# CARD-LEVEL CHECKS (before opening a job page)
# ============================================================

def card_min_experience(text):
    """Minimum years from a card label like '3-6 Yrs', '2+ years', '0 - 2 yrs'. None if absent."""
    match = re.search(r"(\d+)\s*(?:\+|-|–|to)?\s*(?:\d+)?\s*(?:yrs?|years?)", (text or "").lower())
    return int(match.group(1)) if match else None


def posted_age_days(posted_text):
    """Approximate age in days of '6 hours ago' / '1 day ago' / '2 weeks ago' / 'yesterday'. None if unknown."""
    text = (posted_text or "").lower().strip()
    if not text:
        return None
    if re.search(r"just now|just posted|today|few hours|\b(?:minute|hour)s?\b", text):
        return 0
    if "yesterday" in text:
        return 1
    match = re.search(r"(\d+)\s*\+?\s*(day|week|month)s?", text)
    if not match:
        return None
    return int(match.group(1)) * {"day": 1, "week": 7, "month": 30}[match.group(2)]


def is_fresh(posted_text, days):
    """True if the posting is within `days` days (unknown age counts as fresh)."""
    age = posted_age_days(posted_text)
    return age is None or age <= days


def is_relevant(job):
    """Actionable job: not too senior, strong/good resume fit. Drives NEW vs FILTERED."""
    return (job.get("experience_decision") in ("SCRAPE_ELIGIBLE", "REVIEW_UNKNOWN")
            and job.get("resume_fit") in ("STRONG_MATCH", "GOOD_MATCH"))


def evaluate_job(job, max_years=MAX_EXPERIENCE_YEARS, rules=None):
    """Add experience + resume-fit fields to a job dict (in place) and return it."""
    decision, evidence = classify_experience(job.get("description", ""), max_years)
    fit, score, skills = match_resume(job.get("title", ""), job.get("description", ""), rules)
    job.update(
        experience_decision=decision,
        experience_evidence=evidence,
        resume_fit=fit,
        match_score=score,
        matched_skills=skills,
    )
    return job
