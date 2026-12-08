"""Database engine + schema (SQLAlchemy Core), MySQL when configured, else SQLite.

Backend selection (first match wins):
  1. DB_URL                       e.g. mysql+pymysql://user:pass@localhost:3306/jobs
  2. MYSQL_HOST (+ MYSQL_USER, MYSQL_PASSWORD, MYSQL_DATABASE, MYSQL_PORT)
  3. SQLite file output/jobs.db   (default; existing rows are migrated in place)

Values are read from the environment or from a local .env file.
"""

import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote_plus

import sqlalchemy as sa
from sqlalchemy.pool import QueuePool

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SQLITE_PATH = BASE_DIR / "output" / "jobs.db"
ENV_FILE = BASE_DIR / ".env"

metadata = sa.MetaData()

LongText = sa.Text().with_variant(sa.Text(length=16_000_000), "mysql")   # MEDIUMTEXT on MySQL

resumes = sa.Table(
    "resumes", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("filename", sa.String(255), nullable=False),
    sa.Column("file_path", sa.String(1024), nullable=False),      # local path, never a BLOB
    sa.Column("raw_text", LongText),
    sa.Column("skills_json", sa.Text),
    sa.Column("experience_years", sa.Float),
    sa.Column("contact_json", sa.Text),
    sa.Column("is_active", sa.Boolean, nullable=False, default=False),
    sa.Column("uploaded_at", sa.String(19), nullable=False),
)

app_config = sa.Table(
    "app_config", metadata,
    sa.Column("config_key", sa.String(64), primary_key=True),
    sa.Column("value_json", LongText, nullable=False),
    sa.Column("updated_at", sa.String(19), nullable=False),
)

scrape_runs = sa.Table(
    "scrape_runs", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("started_at", sa.String(19), nullable=False),
    sa.Column("finished_at", sa.String(19)),
    sa.Column("sources_json", sa.Text),
    sa.Column("params_json", sa.Text),
    sa.Column("total_target", sa.Integer, default=0),
    sa.Column("total_saved", sa.Integer, default=0),
    sa.Column("total_filtered", sa.Integer, default=0),
    sa.Column("status", sa.String(16), nullable=False, default="RUNNING"),
    sa.Column("error_message", sa.Text),
)

jobs = sa.Table(
    "jobs", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("job_key", sa.String(512), nullable=False, unique=True),
    sa.Column("source", sa.String(64), nullable=False),
    sa.Column("title", sa.String(500), nullable=False),
    sa.Column("company", sa.String(255)),
    sa.Column("location", sa.String(255)),
    sa.Column("job_url", sa.Text),
    sa.Column("search_query", sa.String(255)),
    sa.Column("experience_decision", sa.String(32)),
    sa.Column("experience_evidence", sa.Text),
    sa.Column("resume_fit", sa.String(32)),
    sa.Column("match_score", sa.Integer, default=0),
    sa.Column("matched_skills", sa.Text),
    sa.Column("description", LongText),
    sa.Column("apply_status", sa.String(16), nullable=False, default="NEW"),
    sa.Column("applied_at", sa.String(19)),
    sa.Column("notes", sa.Text),
    sa.Column("scraped_at", sa.String(19), nullable=False),
    sa.Column("scraped_date", sa.String(10)),
    sa.Column("posted_text", sa.String(64)),
    sa.Column("apply_type", sa.String(64)),
    sa.Column("run_id", sa.Integer, sa.ForeignKey("scrape_runs.id"), nullable=True),
)

JOB_INDEXES = [
    sa.Index("idx_jobs_date_status_score", jobs.c.scraped_date, jobs.c.apply_status, jobs.c.match_score),
    sa.Index("idx_jobs_source_date", jobs.c.source, jobs.c.scraped_date),
    sa.Index("idx_jobs_title_company", jobs.c.title, jobs.c.company),
]

# Columns added after the first release of `jobs`: (name, SQL type). Added if missing.
JOB_MIGRATIONS = [
    ("scraped_date", "VARCHAR(10)"), ("posted_text", "VARCHAR(64)"),
    ("apply_type", "VARCHAR(64)"), ("run_id", "INTEGER"),
]


# ============================================================
# ENGINE
# ============================================================

def load_env_file(path=ENV_FILE):
    """Load KEY=VALUE lines from .env into os.environ (existing env vars win)."""
    path = Path(path)
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def resolve_db_url(env=None):
    """Pick the database URL from DB_URL / MYSQL_* settings, else the default SQLite file."""
    env = os.environ if env is None else env
    if env.get("DB_URL"):
        return env["DB_URL"]
    if env.get("MYSQL_HOST"):
        user = quote_plus(env.get("MYSQL_USER", "root"))
        password = quote_plus(env.get("MYSQL_PASSWORD", ""))
        host, port = env["MYSQL_HOST"], env.get("MYSQL_PORT", "3306")
        database = env.get("MYSQL_DATABASE", "jobs")
        return f"mysql+pymysql://{user}:{password}@{host}:{port}/{database}?charset=utf8mb4"
    return f"sqlite:///{DEFAULT_SQLITE_PATH.as_posix()}"


def make_engine(url):
    """SQLAlchemy engine: pooled MySQL (QueuePool, pre-ping) or SQLite (thread-safe for FastAPI)."""
    if url.startswith("sqlite"):
        path = url.split("sqlite:///", 1)[1] if "sqlite:///" in url else ""
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        engine = sa.create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

        @sa.event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")   # UI reads while a scrape writes
            cursor.close()

        return engine
    return sa.create_engine(url, poolclass=QueuePool, pool_size=5, max_overflow=5,
                            pool_pre_ping=True, pool_recycle=3600)


def backend_name(engine):
    return "MySQL" if engine.dialect.name == "mysql" else "SQLite" if engine.dialect.name == "sqlite" \
        else engine.dialect.name


def describe(engine):
    """Backend info for the UI (password hidden) + a live health check."""
    try:
        with engine.connect() as conn:
            conn.execute(sa.text("SELECT 1"))
        healthy, error = True, None
    except Exception as exc:  # noqa: BLE001 - reported to the UI
        healthy, error = False, str(exc)
    url = (engine.url.database or ":memory:") if engine.dialect.name == "sqlite" \
        else engine.url.render_as_string(hide_password=True)
    return {"backend": backend_name(engine), "url": url,
            "healthy": healthy, "error": error}


# ============================================================
# SCHEMA + MIGRATION
# ============================================================

def create_schema(engine):
    """Create missing tables/columns/indexes. Safe to run on every start; keeps existing rows."""
    metadata.create_all(engine)
    existing = {col["name"] for col in sa.inspect(engine).get_columns("jobs")}
    with engine.begin() as conn:
        for name, col_type in JOB_MIGRATIONS:
            if name not in existing:
                conn.execute(sa.text(f"ALTER TABLE jobs ADD COLUMN {name} {col_type}"))
        conn.execute(sa.text(
            "UPDATE jobs SET scraped_date = substr(scraped_at, 1, 10) WHERE scraped_date IS NULL"))
        # Rows saved before FILTERED existed: untouched (NEW) but not relevant -> FILTERED.
        conn.execute(sa.text(
            "UPDATE jobs SET apply_status = 'FILTERED' WHERE apply_status = 'NEW' AND NOT ("
            "COALESCE(experience_decision, '') IN ('SCRAPE_ELIGIBLE', 'REVIEW_UNKNOWN') "
            "AND COALESCE(resume_fit, '') IN ('STRONG_MATCH', 'GOOD_MATCH'))"))
    existing_indexes = {ix["name"] for ix in sa.inspect(engine).get_indexes("jobs")}
    for index in JOB_INDEXES:
        if index.name not in existing_indexes:
            index.create(engine)


def as_url(target):
    """A DB URL, or a plain file path (str/Path) meaning a SQLite database file."""
    target = str(target)
    return target if "://" in target else "sqlite:///" + Path(target).resolve().as_posix()


def get_engine(url=None):
    """Shared, schema-ready engine for a URL or SQLite file path (default: resolved from env/.env)."""
    if url is None:
        load_env_file()
        url = resolve_db_url()
    return _cached_engine(as_url(url))


@lru_cache(maxsize=8)
def _cached_engine(url):
    engine = make_engine(url)
    create_schema(engine)
    return engine
