"""Repository layer over core/db.py (works identically on MySQL and SQLite).

  * config      app_config rows (search / filters / candidate / skills), seeded with neutral defaults
  * resumes     uploaded PDFs on disk + parsed fields (never BLOBs)
  * jobs        every evaluated job (NEW = relevant, FILTERED = remembered noise),
                paginated/filtered UI queries, apply-status updates (Step 2 compatible)
  * scrape_runs one row per scrape with params and saved/filtered counts
  * SeenCache   one query at scrape start -> in-memory sets (no per-card DB lookups)
  * Excel       single "Jobs" sheet, to a file (CLI) or bytes (UI download)

Functions take an SQLAlchemy Engine as first argument (named `conn` where older callers,
e.g. apply/assistant.py, pass it positionally).
"""

import hashlib
import io
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import sqlalchemy as sa
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core import db
from core.db import app_config, jobs, resumes, scrape_runs
from core.matcher import (DEFAULT_IGNORED_GOOGLE_BOARDS, DEFAULT_OFF_STACK_KEYWORDS, DEFAULT_SKILLS,
                          DEFAULT_SKIP_TITLE_KEYWORDS, DEFAULT_STACK_TITLE_KEYWORDS, MatchRules, is_relevant)

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = BASE_DIR / "output"
XLSX_PATH = OUTPUT_DIR / "jobs.xlsx"
PROFILE_FILE = BASE_DIR / "profile.json"     # optional, git-ignored (copy of profile.example.json)
DEFAULT_RESUME = None                        # a fresh install starts with 0 resumes: upload yours in the UI

STARTER_SEARCH = {
    "queries": ["Backend Developer", "Software Engineer"],
    "total_jobs": 50,
    "freshness_days": 1,
    "max_experience_years": 2,
    "location": "India",
    "sources": ["linkedin", "naukri", "google"],
    "allow_intern": False,
}

APPLY_STATUSES = ("NEW", "APPLIED", "SKIPPED", "FAILED", "FILTERED")
BEST_FITS = ("STRONG_MATCH", "GOOD_MATCH")
ACTIONABLE_DECISIONS = ("SCRAPE_ELIGIBLE", "REVIEW_UNKNOWN")
PAGE_SIZE = 20

JOB_FIELDS = [
    "source", "title", "company", "location", "job_url", "search_query",
    "experience_decision", "experience_evidence", "resume_fit", "match_score",
    "matched_skills", "description", "posted_text", "apply_type", "apply_status", "run_id",
]
_LIST_COLUMNS = [c for c in jobs.c if c.name not in ("description", "experience_evidence")]


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ============================================================
# KEYS
# ============================================================

def _norm(text):
    return re.sub(r"\s+", " ", (text or "").strip().lower())


# Query parameters that identify a job (e.g. company career pages using ?gh_jid=123).
_ID_PARAMS = {"gh_jid", "currentjobid", "jobid", "job_id", "id"}


def normalize_url(url):
    """Lower-case, drop fragment, tracking params and trailing slash; keep job-id params."""
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    if not parts.scheme:
        return url.rstrip("/").lower()
    kept = [(k, v) for k, v in parse_qsl(parts.query) if k.lower() in _ID_PARAMS]
    path = parts.path.rstrip("/")
    query = ("?" + urlencode(sorted(kept))) if kept else ""
    return f"{parts.scheme}://{parts.netloc}{path}{query}".lower()


def make_job_key(job):
    """Unique key: explicit job_key, else normalized job URL, else sha1(company|title|location)."""
    if job.get("job_key"):
        return job["job_key"]
    url = normalize_url(job.get("job_url"))
    if url:
        return url
    raw = "|".join(_norm(job.get(k)) for k in ("company", "title", "location"))
    return "hash:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()


# ============================================================
# CONNECT + SEED
# ============================================================

def connect(db_url=None, seed=True):
    """Schema-ready engine (MySQL if configured, else SQLite output/jobs.db), seeded on first use."""
    engine = db.get_engine(db_url)
    if seed:
        seed_defaults(engine)
    return engine


def _load_profile():
    if PROFILE_FILE.exists():
        return json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
    return {}


def default_config(profile=None):
    """Initial app_config values: neutral starter search + built-in filters and starter skills.

    A local profile.json (optional, git-ignored) may override the search defaults.
    """
    profile = profile if profile is not None else _load_profile()
    search = {key: profile.get("search", {}).get(key, value) for key, value in STARTER_SEARCH.items()}
    search["sources"] = [s for s in search["sources"] if s in STARTER_SEARCH["sources"]] or STARTER_SEARCH["sources"]
    return {
        "search": search,
        "filters": {
            "skip_title_keywords": list(DEFAULT_SKIP_TITLE_KEYWORDS),
            "off_stack_keywords": list(DEFAULT_OFF_STACK_KEYWORDS),
            "stack_title_keywords": list(DEFAULT_STACK_TITLE_KEYWORDS),
            "ignored_google_boards": list(DEFAULT_IGNORED_GOOGLE_BOARDS),
        },
        "candidate": {**profile.get("personal", {}), **profile.get("answers", {})},
        "skills": [dict(skill) for skill in DEFAULT_SKILLS],
    }


def seed_defaults(engine, resume_path=DEFAULT_RESUME):
    """Fill missing app_config keys (never overwrites). Optionally seed a resume PDF if none exists."""
    existing = set(get_all_config(engine))
    for key, value in default_config().items():
        if key not in existing:
            set_config(engine, key, value)
    with engine.connect() as conn:
        has_resume = conn.execute(sa.select(sa.func.count()).select_from(resumes)).scalar()
    if not has_resume and resume_path and Path(resume_path).exists():
        from core.resume_parser import parse_resume
        parsed = parse_resume(resume_path)
        add_resume(engine, Path(resume_path).name, resume_path, parsed, activate=True, apply_skills=False)


# ============================================================
# CONFIG
# ============================================================

def get_all_config(engine):
    with engine.connect() as conn:
        rows = conn.execute(sa.select(app_config.c.config_key, app_config.c.value_json)).all()
    return {key: json.loads(value) for key, value in rows}


def get_config(engine, key, default=None):
    with engine.connect() as conn:
        value = conn.execute(sa.select(app_config.c.value_json)
                             .where(app_config.c.config_key == key)).scalar()
    return json.loads(value) if value is not None else default


def set_config(engine, key, value):
    payload = {"value_json": json.dumps(value, ensure_ascii=False), "updated_at": _now()}
    with engine.begin() as conn:
        updated = conn.execute(sa.update(app_config).where(app_config.c.config_key == key).values(**payload))
        if updated.rowcount == 0:
            conn.execute(sa.insert(app_config).values(config_key=key, **payload))
    return value


def load_rules(engine, allow_intern=None):
    """MatchRules built from the stored filters + skills config."""
    search = get_config(engine, "search", {})
    intern = search.get("allow_intern", False) if allow_intern is None else allow_intern
    return MatchRules.from_config(get_config(engine, "filters", {}), get_config(engine, "skills"), intern,
                                  search.get("queries"))


# ============================================================
# RESUMES
# ============================================================

def _resume_dict(row):
    item = dict(row._mapping)
    item["skills"] = json.loads(item.pop("skills_json") or "[]")
    item["contact"] = json.loads(item.pop("contact_json") or "{}")
    item["is_active"] = bool(item["is_active"])
    return item


def add_resume(engine, filename, file_path, parsed, activate=True, apply_skills=True):
    """Store a parsed resume (path only). Optionally make it active and use its skills for scoring."""
    with engine.begin() as conn:
        if activate:
            conn.execute(sa.update(resumes).values(is_active=False))
        result = conn.execute(sa.insert(resumes).values(
            filename=filename, file_path=str(file_path), raw_text=parsed.get("raw_text", ""),
            skills_json=json.dumps(parsed.get("skills", []), ensure_ascii=False),
            experience_years=parsed.get("experience_years"),
            contact_json=json.dumps(parsed.get("contact", {}), ensure_ascii=False),
            is_active=activate, uploaded_at=_now()))
        resume_id = result.inserted_primary_key[0]
    if activate and apply_skills and parsed.get("skills"):
        set_config(engine, "skills", parsed["skills"])
    return resume_id


def list_resumes(engine):
    cols = [c for c in resumes.c if c.name != "raw_text"]
    with engine.connect() as conn:
        rows = conn.execute(sa.select(*cols).order_by(resumes.c.id.desc())).all()
    return [_resume_dict(row) for row in rows]


def get_resume(engine, resume_id):
    with engine.connect() as conn:
        row = conn.execute(sa.select(resumes).where(resumes.c.id == resume_id)).first()
    return _resume_dict(row) if row else None


def active_resume(engine):
    with engine.connect() as conn:
        row = conn.execute(sa.select(resumes).where(resumes.c.is_active == sa.true())
                           .order_by(resumes.c.id.desc())).first()
    return _resume_dict(row) if row else None


def activate_resume(engine, resume_id, apply_skills=True):
    resume = get_resume(engine, resume_id)
    if not resume:
        return None
    with engine.begin() as conn:
        conn.execute(sa.update(resumes).values(is_active=False))
        conn.execute(sa.update(resumes).where(resumes.c.id == resume_id).values(is_active=True))
    if apply_skills and resume["skills"]:
        set_config(engine, "skills", resume["skills"])
    return get_resume(engine, resume_id)


SENIORITY_KEYWORDS = ("senior", "sr", "lead")


def configure_from_resume(engine, skills=None, queries=None, experience_years=None):
    """Point search settings at a resume: skills, target titles, max experience and seniority filter.

    Returns what changed, e.g. {"skills": 12, "queries": [...], "max_experience_years": 6,
    "seniority": "allowed"}.
    """
    changes = {}
    if skills:
        set_config(engine, "skills", skills)
        changes["skills"] = len(skills)
    search = get_config(engine, "search", {}) or {}
    if queries:
        search["queries"] = list(queries)
        changes["queries"] = list(queries)
    if isinstance(experience_years, (int, float)) and experience_years >= 0:
        years = min(15, max(1, round(experience_years)))
        search["max_experience_years"] = years
        changes["max_experience_years"] = years
        filters = get_config(engine, "filters", {}) or {}
        stored = filters.get("skip_title_keywords")
        skip = list(DEFAULT_SKIP_TITLE_KEYWORDS if stored is None else stored)
        if years >= 4:
            new_skip = [k for k in skip if k.strip().lower() not in SENIORITY_KEYWORDS]
            changes["seniority"] = "allowed"
        else:
            present = {k.strip().lower() for k in skip}
            new_skip = skip + [k for k in SENIORITY_KEYWORDS if k not in present]
            changes["seniority"] = "skipped"
        if new_skip != skip or stored is None:
            filters["skip_title_keywords"] = new_skip
            set_config(engine, "filters", filters)
    if "queries" in changes or "max_experience_years" in changes:
        set_config(engine, "search", search)
    return changes


# ============================================================
# SEEN CACHE (one query per scrape run)
# ============================================================

class SeenCache:
    """In-memory sets of stored job keys and (title, company) pairs.

    Loaded with ONE query at the start of a scrape; scrapers check it instead of
    querying the DB per card, and add() keeps it current as jobs are saved.
    """

    def __init__(self, keys=(), pairs=()):
        self.keys = set(keys)
        self.pairs = set(pairs)

    @classmethod
    def load(cls, engine):
        with engine.connect() as conn:
            rows = conn.execute(sa.select(jobs.c.job_key, jobs.c.title, jobs.c.company)).all()
        return cls((r.job_key for r in rows), ((_norm(r.title), _norm(r.company)) for r in rows))

    def has_key(self, key):
        return key in self.keys

    def has_url(self, url):
        return bool(url) and normalize_url(url) in self.keys

    def has_title_company(self, title, company):
        return bool(title and company) and (_norm(title), _norm(company)) in self.pairs

    def seen(self, job_url=None, title=None, company=None, key=None):
        return ((key is not None and self.has_key(key)) or self.has_url(job_url)
                or self.has_title_company(title, company))

    def add(self, job):
        self.keys.add(make_job_key(job))
        if job.get("title") and job.get("company"):
            self.pairs.add((_norm(job["title"]), _norm(job["company"])))

    def __len__(self):
        return len(self.keys)


# ============================================================
# JOB WRITES
# ============================================================

def _insert_ignore(engine):
    if engine.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
        return insert(jobs).on_conflict_do_nothing(index_elements=["job_key"])
    if engine.dialect.name == "mysql":
        from sqlalchemy.dialects.mysql import insert
        return insert(jobs).prefix_with("IGNORE")
    return sa.insert(jobs)


def save_job(conn, job):
    """Insert a job if new. Returns True if inserted, False if it already existed.

    Never overwrites an existing row (so apply_status set by the user survives re-scrapes).
    """
    engine = conn
    record = {field: job.get(field) for field in JOB_FIELDS}
    record["match_score"] = int(record.get("match_score") or 0)
    record["apply_status"] = record.get("apply_status") or "NEW"
    record["job_key"] = make_job_key(job)
    record["scraped_at"] = job.get("scraped_at") or _now()
    record["scraped_date"] = job.get("scraped_date") or record["scraped_at"][:10]
    for column in ("title", "company", "location", "search_query", "posted_text", "apply_type"):
        if record.get(column):
            record[column] = str(record[column])[:jobs.c[column].type.length or 500]
    try:
        with engine.begin() as connection:
            result = connection.execute(_insert_ignore(engine), [record])
        return result.rowcount == 1
    except sa.exc.IntegrityError:
        return False


def save_evaluated(conn, job):
    """Store an evaluated job as NEW (relevant) or FILTERED (kept only as memory).

    Returns True only for a newly inserted relevant job: that is what counts toward --total.
    """
    relevant = is_relevant(job)
    job["apply_status"] = "NEW" if relevant else "FILTERED"
    return save_job(conn, job) and relevant


def key_exists(conn, job_key):
    with conn.connect() as c:
        return c.execute(sa.select(jobs.c.id).where(jobs.c.job_key == job_key).limit(1)).first() is not None


def job_exists(conn, job_url=None, title=None, company=None):
    """True if the job is stored (by URL, or title + company). Prefer SeenCache in scrapers."""
    if job_url and key_exists(conn, normalize_url(job_url)):
        return True
    if title and company:
        with conn.connect() as c:
            row = c.execute(sa.select(jobs.c.id).where(
                sa.func.lower(sa.func.trim(jobs.c.title)) == _norm(title),
                sa.func.lower(sa.func.trim(jobs.c.company)) == _norm(company)).limit(1)).first()
        return row is not None
    return False


def set_apply_status(conn, job_id, status, notes=None):
    """Record an application outcome (APPLIED / SKIPPED / FAILED / NEW / FILTERED)."""
    if status not in APPLY_STATUSES:
        raise ValueError(f"Unknown apply status: {status}")
    values = {"apply_status": status, "notes": notes}
    if status == "APPLIED":
        values["applied_at"] = _now()
    with conn.begin() as c:
        c.execute(sa.update(jobs).where(jobs.c.id == job_id).values(**values))


def update_job(engine, job_id, apply_status=None, notes=None):
    """UI edit: change status and/or notes (notes kept when not given)."""
    values = {}
    if apply_status is not None:
        if apply_status not in APPLY_STATUSES:
            raise ValueError(f"Unknown apply status: {apply_status}")
        values["apply_status"] = apply_status
        values["applied_at"] = _now() if apply_status == "APPLIED" else None
    if notes is not None:
        values["notes"] = notes
    if values:
        with engine.begin() as c:
            c.execute(sa.update(jobs).where(jobs.c.id == job_id).values(**values))
    return get_job(engine, job_id)


# ============================================================
# JOB READS (UI + Step 2)
# ============================================================

def _status_order():
    return sa.case({"NEW": 0, "APPLIED": 1, "SKIPPED": 2}, value=jobs.c.apply_status, else_=3)


def _actionable():
    return sa.or_(
        sa.and_(jobs.c.experience_decision.in_(ACTIONABLE_DECISIONS), jobs.c.resume_fit.in_(BEST_FITS),
                jobs.c.apply_status != "FILTERED"),
        jobs.c.apply_status == "APPLIED")


def resolve_date(value, today=None):
    """'today' / 'yesterday' / 'YYYY-MM-DD' -> ISO date; 'all' or empty -> None."""
    today = today or date.today()
    value = (value or "all").strip().lower()
    if value in ("", "all"):
        return None
    if value == "today":
        return today.isoformat()
    if value == "yesterday":
        return (today - timedelta(days=1)).isoformat()
    return date.fromisoformat(value).isoformat()


def job_conditions(filters=None):
    """WHERE clauses for UI/export filters: date, source, fit, status, q, view."""
    filters = filters or {}
    conditions = []
    if filters.get("view", "actionable") != "all":
        conditions.append(_actionable())
    day = resolve_date(filters.get("date"))
    if day:
        conditions.append(jobs.c.scraped_date == day)
    source = (filters.get("source") or "").strip()
    if source:     # "google" also matches "google:linkedin", ...
        conditions.append(sa.or_(jobs.c.source == source, jobs.c.source.like(f"{source}:%")))
    if filters.get("fit"):
        conditions.append(jobs.c.resume_fit == filters["fit"])
    if filters.get("status"):
        conditions.append(jobs.c.apply_status == filters["status"])
    query = (filters.get("q") or "").strip().lower()
    if query:
        like = f"%{query}%"
        conditions.append(sa.or_(sa.func.lower(jobs.c.title).like(like),
                                 sa.func.lower(jobs.c.company).like(like),
                                 sa.func.lower(jobs.c.matched_skills).like(like)))
    return conditions


def _ordered(statement):
    return statement.order_by(jobs.c.scraped_date.desc(), _status_order(), jobs.c.match_score.desc(),
                              jobs.c.id.desc())


def query_jobs(engine, filters=None, page=1, page_size=PAGE_SIZE):
    """One page of jobs (no descriptions) + total count, sorted like the Excel sheet."""
    page, page_size = max(1, int(page)), max(1, min(200, int(page_size)))
    conditions = job_conditions(filters)
    with engine.connect() as conn:
        total = conn.execute(sa.select(sa.func.count()).select_from(jobs).where(*conditions)).scalar()
        pages = max(1, -(-total // page_size))
        page = min(page, pages)          # filters changed / last row moved: never an empty page 2 of 1
        rows = conn.execute(_ordered(sa.select(*_LIST_COLUMNS).where(*conditions))
                            .limit(page_size).offset((page - 1) * page_size)).all()
    return {"items": [dict(r._mapping) for r in rows], "total": total, "page": page,
            "page_size": page_size, "pages": pages}


def get_job(engine, job_id):
    with engine.connect() as conn:
        row = conn.execute(sa.select(jobs).where(jobs.c.id == job_id)).first()
    return dict(row._mapping) if row else None


def list_sources(engine):
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(sa.select(jobs.c.source).distinct().order_by(jobs.c.source))]


def list_dates(engine, limit=30):
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(sa.select(jobs.c.scraped_date).distinct()
                                           .where(jobs.c.scraped_date.isnot(None))
                                           .order_by(jobs.c.scraped_date.desc()).limit(limit))]


def apply_queue(conn, sources=None, limit=10):
    """Best NEW, experience-eligible, strong/good-fit jobs, highest score first (Step 2)."""
    statement = sa.select(jobs).where(jobs.c.apply_status == "NEW",
                                      jobs.c.experience_decision == "SCRAPE_ELIGIBLE",
                                      jobs.c.resume_fit.in_(BEST_FITS))
    if sources:   # "google" also matches "google:linkedin", "google:company", ...
        statement = statement.where(sa.or_(*[sa.or_(jobs.c.source == s, jobs.c.source.like(f"{s}:%"))
                                             for s in sources]))
    statement = statement.order_by(jobs.c.match_score.desc(), jobs.c.id.asc()).limit(int(limit))
    with conn.connect() as c:
        return [dict(r._mapping) for r in c.execute(statement)]


def kpis(engine, today=None):
    """Numbers for the UI cards."""
    today = (today or date.today()).isoformat()
    count = sa.func.count()
    queries = {
        "today_new": sa.select(count).select_from(jobs).where(jobs.c.scraped_date == today,
                                                              jobs.c.apply_status == "NEW"),
        "strong_new": sa.select(count).select_from(jobs).where(jobs.c.apply_status == "NEW",
                                                               jobs.c.resume_fit == "STRONG_MATCH"),
        "ready": sa.select(count).select_from(jobs).where(jobs.c.apply_status == "NEW",
                                                          jobs.c.experience_decision == "SCRAPE_ELIGIBLE",
                                                          jobs.c.resume_fit.in_(BEST_FITS)),
        "applied": sa.select(count).select_from(jobs).where(jobs.c.apply_status == "APPLIED"),
        "total": sa.select(count).select_from(jobs),
    }
    with engine.connect() as conn:
        return {name: conn.execute(q).scalar() for name, q in queries.items()}


def status_counts(conn):
    """Counts for `main.py status`: totals, today's, and grouped lists of (value, count)."""
    engine = conn
    counts = {}
    with engine.connect() as c:
        for column in ("source", "experience_decision", "resume_fit", "apply_status"):
            col = jobs.c[column]
            rows = c.execute(sa.select(sa.func.coalesce(col, "-"), sa.func.count())
                             .group_by(sa.func.coalesce(col, "-")).order_by(sa.func.count().desc())).all()
            counts[column] = [(value, n) for value, n in rows]
        today = date.today().isoformat()
        counts["total"] = c.execute(sa.select(sa.func.count()).select_from(jobs)).scalar()
        counts["today_total"] = c.execute(sa.select(sa.func.count()).select_from(jobs)
                                          .where(jobs.c.scraped_date == today)).scalar()
        counts["today_new"] = c.execute(sa.select(sa.func.count()).select_from(jobs)
                                        .where(jobs.c.scraped_date == today, jobs.c.apply_status == "NEW")).scalar()
        counts["sheet_rows"] = c.execute(sa.select(sa.func.count()).select_from(jobs)
                                         .where(_actionable())).scalar()
    return counts


# ============================================================
# SCRAPE RUNS
# ============================================================

def create_run(engine, sources, params, total_target):
    with engine.begin() as conn:
        result = conn.execute(sa.insert(scrape_runs).values(
            started_at=_now(), sources_json=json.dumps(sources), params_json=json.dumps(params),
            total_target=total_target, total_saved=0, total_filtered=0, status="RUNNING"))
        return result.inserted_primary_key[0]


def update_run(engine, run_id, **values):
    if run_id is None:
        return
    with engine.begin() as conn:
        conn.execute(sa.update(scrape_runs).where(scrape_runs.c.id == run_id).values(**values))


def finish_run(engine, run_id, status, saved, filtered, error=None):
    update_run(engine, run_id, finished_at=_now(), status=status, total_saved=saved,
               total_filtered=filtered, error_message=error)


def list_runs(engine, limit=50):
    with engine.connect() as conn:
        rows = conn.execute(sa.select(scrape_runs).order_by(scrape_runs.c.id.desc()).limit(limit)).all()
    runs = []
    for row in rows:
        item = dict(row._mapping)
        item["sources"] = json.loads(item.pop("sources_json") or "[]")
        item["params"] = json.loads(item.pop("params_json") or "{}")
        runs.append(item)
    return runs


def mark_stale_runs(engine):
    """Runs left RUNNING by a crashed/closed process -> FAILED (called at UI start)."""
    with engine.begin() as conn:
        conn.execute(sa.update(scrape_runs).where(scrape_runs.c.status == "RUNNING")
                     .values(status="FAILED", finished_at=_now(), error_message="Interrupted (process ended)"))


# ============================================================
# SINGLE-SHEET EXCEL REPORT
# ============================================================

SHEET_NAME = "Jobs"
# (header, width)
SHEET_COLUMNS = [
    ("Date", 11), ("Status", 10), ("Match %", 9), ("Fit", 14), ("Job Title", 45),
    ("Company", 28), ("Location", 26), ("Source", 18), ("Posted", 15), ("Experience", 13),
    ("Apply Type", 13), ("Matched Skills", 45), ("Apply Link", 11), ("Notes", 30),
]
_EXPERIENCE_LABELS = {"SCRAPE_ELIGIBLE": "Eligible", "REVIEW_UNKNOWN": "Check JD", "SKIP_EXPERIENCED": "Too senior"}

_FILLS = {
    "STRONG_MATCH": PatternFill("solid", fgColor="C6EFCE"),   # soft green
    "GOOD_MATCH": PatternFill("solid", fgColor="FFF2CC"),     # soft yellow
    "APPLIED": PatternFill("solid", fgColor="DDEBF7"),        # soft blue
    "HEADER": PatternFill("solid", fgColor="1F4E78"),
}


def sheet_rows(conn, filters=None):
    """Rows for the Jobs sheet (actionable by default), sorted date desc / NEW first / score desc."""
    with conn.connect() as c:
        rows = c.execute(_ordered(sa.select(*_LIST_COLUMNS).where(*job_conditions(filters)))).all()
    return [dict(r._mapping) for r in rows]


def _row_values(job):
    return [
        job["scraped_date"], job["apply_status"], job["match_score"], job["resume_fit"],
        job["title"], job["company"], job["location"], job["source"], job["posted_text"] or "",
        _EXPERIENCE_LABELS.get(job["experience_decision"], job["experience_decision"] or ""),
        job["apply_type"] or "", job["matched_skills"] or "", "Open" if job["job_url"] else "",
        job["notes"] or "",
    ]


def _style_sheet(ws, rows):
    header_font = Font(bold=True, color="FFFFFF")
    for col, (_, width) in enumerate(SHEET_COLUMNS, 1):
        cell = ws.cell(row=1, column=col)
        cell.font, cell.fill = header_font, _FILLS["HEADER"]
        ws.column_dimensions[get_column_letter(col)].width = width
    link_col = [h for h, _ in SHEET_COLUMNS].index("Apply Link") + 1
    for r, job in enumerate(rows, 2):
        fit_fill = _FILLS.get(job["resume_fit"])
        if fit_fill:
            ws.cell(row=r, column=4).fill = fit_fill
            ws.cell(row=r, column=3).fill = fit_fill
        if job["apply_status"] == "APPLIED":
            ws.cell(row=r, column=2).fill = _FILLS["APPLIED"]
        if job["job_url"]:
            link = ws.cell(row=r, column=link_col)
            link.hyperlink = job["job_url"]
            link.font = Font(color="0563C1", underline="single")
        ws.cell(row=r, column=5).alignment = Alignment(wrap_text=False)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(SHEET_COLUMNS))}{max(len(rows) + 1, 1)}"


def build_workbook(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    ws.append([header for header, _ in SHEET_COLUMNS])
    for job in rows:
        ws.append(_row_values(job))
    _style_sheet(ws, rows)
    return wb


def export_excel(conn, xlsx_path=XLSX_PATH, filters=None):
    """Write the single "Jobs" sheet to a file. Returns the number of job rows written."""
    rows = sheet_rows(conn, filters)
    xlsx_path = Path(xlsx_path)
    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    build_workbook(rows).save(xlsx_path)
    return len(rows)


def export_excel_bytes(engine, filters=None):
    """The same sheet as bytes (UI download). Returns (bytes, row_count)."""
    rows = sheet_rows(engine, filters)
    buffer = io.BytesIO()
    build_workbook(rows).save(buffer)
    return buffer.getvalue(), len(rows)


def safe_export(conn, xlsx_path=XLSX_PATH):
    """Export, but only warn (never crash) if Excel has the file open."""
    try:
        rows = export_excel(conn, xlsx_path)
        print(f"Excel saved: {xlsx_path} ({rows} actionable jobs in sheet '{SHEET_NAME}')")
    except PermissionError:
        print(f"WARNING: could not write {xlsx_path} (is it open in Excel?). "
              "Close it and run: python main.py export")
