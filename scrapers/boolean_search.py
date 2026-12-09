"""LinkedIn Boolean search builder, shared by the Jobs and Hiring Posts scrapers.

Plain job titles stay plain in app_config (Naukri / Google Jobs / role detection use them);
LinkedIn gets them on the fly as compact Boolean strings built from YOUR profile:

  ("Java Backend Developer" OR "Spring Boot Developer" OR ("Backend Developer" AND "Java"))
      NOT (Senior OR Sr OR Lead OR Architect OR Principal OR Staff OR Manager OR Intern)

Rules (LinkedIn's official syntax): straight "quotes", UPPERCASE AND / OR / NOT, ( ) only.
  * at most 4 titles per OR group: more titles are split into further batches, never dropped;
  * a generic title (one that names none of your core skills) is paired with your #1 skill;
  * NOT words come from your title filters (rules.skip_title) and experience, never a word
    that appears in one of your own target titles ("QA Lead" never excludes Lead), max 8;
  * a query that is already Boolean (has a quote or AND / OR / NOT) passes through untouched.
"""

import re

from core.matcher import keyword_pattern

MAX_TITLES_PER_QUERY = 4
MAX_NOT_TERMS = 8

# Seniority words, most useful first (only the ones present in your title filters are used).
SENIORITY_ORDER = ("senior", "sr", "lead", "architect", "principal", "staff", "manager", "director",
                   "head", "vp", "avp")
SENIOR_PROFILE_KEEP = ("senior", "sr", "lead")          # never excluded for 4+ years' experience
JUNIOR_NOISE = ("intern", "fresher", "trainee")          # excluded for 5+ years' experience
ACRONYMS = {"vp", "avp", "sde", "qa", "it"}

# Words that say nothing about the stack/domain: a title made only of these is "generic"
# and gets paired with your #1 skill.
GENERIC_TITLE_WORDS = {
    "developer", "developers", "engineer", "engineers", "engineering", "consultant", "consultants",
    "analyst", "analysts", "specialist", "associate", "executive", "programmer", "administrator",
    "admin", "architect", "manager", "lead", "senior", "junior", "sr", "jr", "software", "application",
    "applications", "backend", "back", "end", "frontend", "front", "full", "stack", "fullstack", "web",
    "functional", "technical", "techno", "data", "business", "it", "team", "member", "trainee", "intern",
    "fresher", "entry", "level", "i", "ii", "iii", "of", "and", "the", "for", "in", "with", "role",
    "professional", "expert", "officer", "coordinator", "support", "system", "systems", "solution",
    "solutions", "platform", "product", "project", "process", "services", "service", "tech",
}

SEEKER_PHRASES = ("open to work", "seeking job", "looking for job")
HIRING_INTENT = ("we are hiring", "hiring", "send cv", "share resume", "email", "gmail")

_OPERATOR = re.compile(r"\s(?:AND|OR|NOT)\s")
_UNSAFE = re.compile(r"[\"“”‘’'`*+{}\[\]()<>]")
_WORD = re.compile(r"^[a-z]{2,}$")


# ============================================================
# SMALL HELPERS
# ============================================================

def is_boolean(query):
    """True if the query already uses Boolean syntax (passed through untouched)."""
    query = query or ""
    return '"' in query or bool(_OPERATOR.search(f" {query} "))


def clean_phrase(text):
    """Text safe inside "...": no quotes / brackets / * + - { } [ ], single spaces."""
    text = re.split(r"\s*\(", text or "", maxsplit=1)[0]        # "Cloud (AWS / Azure)" -> "Cloud"
    text = _UNSAFE.sub(" ", text).replace("-", " ").replace("–", " ").replace("—", " ")
    return re.sub(r"\s+", " ", text).strip()


def quoted(text):
    return f'"{clean_phrase(text)}"'


def display_word(word):
    return word.upper() if word in ACRONYMS else word.capitalize()


def _in_any(word, queries):
    pattern = re.compile(keyword_pattern(word), re.IGNORECASE)
    return any(pattern.search(q or "") for q in queries)


def _unique_titles(queries):
    seen, titles = set(), []
    for query in queries or []:
        title = clean_phrase(query) if not is_boolean(query) else (query or "").strip()
        if title and title.lower() not in seen:
            seen.add(title.lower())
            titles.append(title)
    return titles


# ============================================================
# PROFILE-DRIVEN PARTS
# ============================================================

def primary_skill(rules):
    """Your #1 core skill ('Java', 'SAP SD'...) or None (no resume skills yet)."""
    if rules is None or not getattr(rules, "custom_skills", False) or not rules.primary:
        return None
    return clean_phrase(rules.primary[0]) or None


def is_specific_title(title, rules):
    """True if the title names a stack/domain ('Java Developer', 'SAP SD Consultant', 'SDET'),
    False for a generic one made only of role words ('Backend Developer', 'Functional Consultant')."""
    primary = primary_skill(rules)
    if primary is None:
        return True                                        # nothing to pair with
    if re.search(keyword_pattern(primary), title, re.IGNORECASE):
        return True
    words = re.findall(r"[a-z0-9#.+/]+", title.lower())
    return any(word not in GENERIC_TITLE_WORDS for word in words)


def title_clause(title, rules):
    """'"Java Developer"' or '("Backend Developer" AND "Java")' for a generic title."""
    if is_boolean(title):
        return title
    if is_specific_title(title, rules):
        return quoted(title)
    return f'({quoted(title)} AND {quoted(primary_skill(rules))})'


def fallback_query(title, rules):
    """One title on its own (no NOT): '"Java Developer"' or '"Backend Developer" AND "Java"'."""
    clause = title_clause(title, rules)
    return clause[1:-1] if clause.startswith("(") and clause.endswith(")") else clause


def exclusion_words(queries, opts, rules, limit=MAX_NOT_TERMS):
    """NOT words from your title filters + experience (never words from your own titles)."""
    exp = getattr(opts, "exp", 2)
    exp = 2 if exp is None else int(exp)
    allow_intern = bool(getattr(opts, "allow_intern", False) or getattr(rules, "allow_intern", False))
    targets = [q for q in queries or [] if q]

    if exp >= 5:
        words = [] if allow_intern else list(JUNIOR_NOISE)
    else:
        configured = [kw.strip().lower() for kw, _ in getattr(rules, "skip_title", []) or []]
        configured = [w for w in configured if _WORD.match(w) and w not in ("and", "or", "not")]
        ordered = [w for w in SENIORITY_ORDER if w in configured]
        ordered += [w for w in configured if w not in ordered]
        if exp >= 4:
            ordered = [w for w in ordered if w not in SENIOR_PROFILE_KEEP]
        words = ordered
        if not allow_intern:
            words = [w for w in words if w != "intern"]
            words = words[:limit - 1] + ["intern"]
    words = [w for w in dict.fromkeys(words) if not _in_any(w, targets)]
    return [display_word(w) for w in words[:limit]]


def not_clause(terms):
    return f" NOT ({' OR '.join(terms)})" if terms else ""


def _strip_hiring(query):
    """'Java Developer hiring' -> 'Java Developer' (Boolean queries are left alone)."""
    if is_boolean(query):
        return query
    return " ".join(w for w in (query or "").split() if w.lower() != "hiring")


def _batches(titles, size=MAX_TITLES_PER_QUERY):
    return [titles[i:i + size] for i in range(0, len(titles), size)]


def _or_group(clauses):
    return clauses[0] if len(clauses) == 1 else f"({' OR '.join(clauses)})"


# ============================================================
# PLANS: [(boolean_query, [fallback queries], [titles])]
# ============================================================

def job_query_plan(queries, opts, rules):
    """LinkedIn Jobs: batched Boolean queries + per-title fallbacks for 0-card batches."""
    titles = _unique_titles(queries)
    plain = [t for t in titles if not is_boolean(t)]
    exclusions = not_clause(exclusion_words(plain, opts, rules))
    plan = []
    for batch in _batches(plain):
        query = _or_group([title_clause(t, rules) for t in batch]) + exclusions
        plan.append((query, [fallback_query(t, rules) for t in batch], batch))
    plan += [(t, [], [t]) for t in titles if is_boolean(t)]
    return plan


def post_query_plan(queries, opts, rules):
    """LinkedIn Hiring Posts: titles AND hiring intent NOT job-seeker chatter + your exclusions."""
    titles = _unique_titles(_strip_hiring(q) for q in queries or [])
    plain = [t for t in titles if not is_boolean(t)]
    seekers = [f'"{p}"' for p in SEEKER_PHRASES]
    terms = seekers + exclusion_words(plain, opts, rules, MAX_NOT_TERMS - len(seekers))
    intent = " AND (" + " OR ".join(f'"{p}"' for p in HIRING_INTENT) + ")"
    plan = []
    for batch in _batches(plain):
        query = _or_group([title_clause(t, rules) for t in batch]) + intent + not_clause(terms)
        plan.append((query, [f"{quoted(t)} hiring" for t in batch], batch))
    plan += [(t, [], [t]) for t in titles if is_boolean(t)]
    return plan
