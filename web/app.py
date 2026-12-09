"""FastAPI server for the local job portal (Step 1).

Run with `python main.py ui` (uvicorn on 127.0.0.1:8000).

  GET  /                          single-page UI (web/static/index.html)
  GET  /api/jobs                  paginated, filtered jobs (date/source/fit/status/q/view)
  GET  /api/jobs/{id}             one job + JD split into highlighted skill segments
  PATCH /api/jobs/{id}            set apply_status / notes
  GET  /api/meta                  KPI cards, sources, dates, DB info
  GET  /api/export                single-sheet "Jobs" .xlsx for the current filters
  GET/PUT /api/config[/{key}]     search / filters / skills (+ candidate, kept for Step 2)
  GET  /api/resumes, POST /api/resumes/upload, POST /api/resumes/{id}/activate,
  GET  /api/resumes/{id}/download
  POST /api/scrape, POST /api/scrape/stop, GET /api/scrape/status, GET /api/scrape/events (SSE)
  POST /api/browser/login         open the browser profile on LinkedIn + Naukri sign-in pages
  GET  /api/posts, GET/PATCH /api/posts/{id}, GET /api/posts/meta, GET /api/posts/export?format=xlsx|json,
  POST /api/posts/scrape          LinkedIn hiring posts (same one-browser lock as job scrapes)
  GET  /api/runs                  scrape history
"""

import asyncio
import json
import re
import sys
import threading
import time
from datetime import date, datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

from core import browser, contacts, db, resume_parser, storage
from scrapers import runner

STATIC_DIR = Path(__file__).resolve().parent / "static"
CONFIG_KEYS = ("search", "filters", "candidate", "skills")
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


# ============================================================
# SCRAPE MANAGER (one run at a time, in a worker thread)
# ============================================================

class ScrapeManager:
    """Runs scrapes in a background thread and buffers their events for SSE.

    Playwright needs a Proactor event loop on Windows, so each run gets its own
    loop in its own thread (independent of uvicorn's loop). Only one browser task at
    a time (a scrape OR the sign-in browser): the persistent profile allows one browser.
    """

    def __init__(self, run_func=None, keep_events=500, login_func=None, posts_func=None):
        self.run_func = run_func or runner.run_scrape
        self.posts_func = posts_func or runner.run_posts_scrape
        self.login_func = login_func or browser.open_sign_in_browser
        self.browser_open = False
        self.keep_events = keep_events
        self.lock = threading.Lock()
        self.events = []
        self.seq = 0
        self.thread = None
        self.stop_event = threading.Event()
        self.state = self._idle_state()

    @staticmethod
    def _idle_state():
        return {"running": False, "run_id": None, "source": None, "saved": 0, "filtered": 0,
                "target": 0, "action_required": None, "status": None, "params": None, "kind": None}

    def push(self, event, message, **data):
        """Status callback given to the scrapers (thread-safe)."""
        with self.lock:
            self.seq += 1
            item = {"seq": self.seq, "type": event, "message": message, "time": datetime.now().strftime("%H:%M:%S"),
                    **{k: v for k, v in data.items() if isinstance(v, (str, int, float, bool, dict, list, type(None)))}}
            self.events = (self.events + [item])[-self.keep_events:]
            state = self.state
            for key in ("saved", "filtered", "source", "run_id"):
                if key in data:
                    state[key] = data[key]
            if event == "action_required":
                state["action_required"] = message
            elif event in ("action_cleared", "run_finished"):
                state["action_required"] = None
            if event == "run_finished":
                state["status"] = data.get("status")

    def events_after(self, seq):
        with self.lock:
            return [e for e in self.events if e["seq"] > seq]

    def status(self):
        with self.lock:
            return {**self.state, "last_seq": self.seq, "browser_open": self.browser_open,
                    "stop_requested": self.stop_event.is_set() and self.state["running"]}

    def start(self, engine, params, kind="jobs"):
        """Start a job scrape (kind='jobs') or a hiring-posts run (kind='posts'); one at a time."""
        with self.lock:
            if self.state["running"]:
                what = "hiring posts search" if self.state.get("kind") == "posts" else "job search"
                raise RuntimeError(f"A {what} is already running: wait for it or click Stop")
            if self.browser_open:
                raise RuntimeError("Close the sign-in browser window first, then start the search")
            self.stop_event = threading.Event()
            self.state = {**self._idle_state(), "running": True, "target": params["total"], "params": params,
                          "kind": kind}
        func = self.posts_func if kind == "posts" else self.run_func
        self.thread = threading.Thread(target=self._worker, args=(engine, params, func), daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.push("stopping", "Stop requested: finishing the current job, then saving progress...")

    def open_sign_in(self):
        """Open the browser profile on the sign-in pages (no scrape may be running)."""
        with self.lock:
            if self.state["running"]:
                raise RuntimeError("A scrape is running: wait for it to finish or click Stop first")
            if self.browser_open:
                raise RuntimeError("The sign-in browser is already open")
            self.browser_open = True
        self.thread = threading.Thread(target=self._login_worker, daemon=True)
        self.thread.start()

    @staticmethod
    def _run_in_new_loop(coroutine_factory):
        loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(coroutine_factory())
        finally:
            loop.close()

    def _worker(self, engine, params, func=None):
        func = func or self.run_func
        try:
            self._run_in_new_loop(lambda: func(engine, params, on_status=self.push, stop_event=self.stop_event))
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            self.push("run_finished", f"Run failed: {exc}", status="FAILED")
        finally:
            with self.lock:
                self.state["running"] = False

    def _login_worker(self):
        try:
            self._run_in_new_loop(lambda: self.login_func(on_status=self.push))
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            self.push("error", f"Could not open the sign-in browser: {exc}")
        finally:
            with self.lock:
                self.browser_open = False


# ============================================================
# HELPERS
# ============================================================

def highlight_segments(text, rules):
    """Split a JD into [[text, skill_name_or_null], ...] using the configured skill regexes."""
    spans = []
    for name, regex, _ in rules.skills:
        spans.extend((m.start(), m.end(), name) for m in regex.finditer(text or "") if m.end() > m.start())
    spans.sort()
    segments, pos = [], 0
    for start, end, name in spans:
        if start < pos:
            continue
        if start > pos:
            segments.append([text[pos:start], None])
        segments.append([text[start:end], name])
        pos = end
    if pos < len(text or ""):
        segments.append([text[pos:], None])
    return segments


def _filters(date_: str, source: str, fit: str, status: str, q: str, view: str, strict: bool = False):
    return {"date": date_, "source": source, "fit": fit, "status": status, "q": q, "view": view,
            "strict": strict}


def _strict(eng):
    """The "Strict experience" search setting."""
    return bool((storage.get_config(eng, "search", {}) or {}).get("strict_experience"))


def _validate_config(key, value):
    if key == "skills":
        if not isinstance(value, list):
            raise ValueError("skills must be a list")
        for skill in value:
            if not isinstance(skill, dict) or not str(skill.get("name", "")).strip():
                raise ValueError("each skill needs a name")
            skill["weight"] = int(skill.get("weight", 1))
            if skill["weight"] not in (1, 2, 3):
                raise ValueError(f"weight for {skill['name']!r} must be 1, 2 or 3")
            if skill.get("pattern"):
                re.compile(skill["pattern"])
    elif not isinstance(value, dict):
        raise ValueError(f"{key} must be an object")
    if key == "filters":
        for name in ("skip_title_keywords", "off_stack_keywords", "stack_title_keywords", "ignored_google_boards"):
            items = value.get(name, [])
            if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
                raise ValueError(f"{name} must be a list of strings")
    if key == "search":
        # resolve_params treats empty values as "use the default", so check the saved defaults directly
        if not [s for s in value.get("sources") or [] if s in runner.SOURCES]:
            raise ValueError("Select at least one source")
        # queries may be empty until a resume is uploaded; Find Jobs asks for them (resolve_params)
        if not isinstance(value.get("queries", []), list):
            raise ValueError("queries must be a list")
        if not isinstance(value.get("strict_experience", False), bool):
            raise ValueError("strict_experience must be true or false")
        if not isinstance(value.get("linkedin_boolean", True), bool):
            raise ValueError("linkedin_boolean must be true or false")
        value["work_mode"] = runner.normalize_work_mode(value.get("work_mode", ""))
        for name in ("total_jobs", "freshness_days", "max_experience_years"):
            if not isinstance(value.get(name), int) or value[name] < (0 if name == "max_experience_years" else 1):
                raise ValueError(f"{name} must be a whole number")
        checked = {k: value.get(k2) for k, k2 in (
            ("sources", "sources"), ("total", "total_jobs"), ("days", "freshness_days"),
            ("exp", "max_experience_years"), ("location", "location"))}
        runner.resolve_params(None, {**checked, "queries": ["(checked at Find Jobs)"]})
    return value


class JobUpdate(BaseModel):
    apply_status: str | None = None
    notes: str | None = None


class PostUpdate(BaseModel):
    status: str | None = None
    notes: str | None = None


class PostsScrapeRequest(BaseModel):
    total: int | None = None
    days: int | None = None
    queries: list[str] | None = None


def _post_filters(date_: str, contact: str, status: str, q: str, view: str):
    return {"date": date_, "contact": contact, "status": status, "q": q, "view": view}


class ConfigValue(BaseModel):
    value: object


class ScrapeRequest(BaseModel):
    sources: list[str] | None = None
    total: int | None = None
    days: int | None = None
    exp: int | None = None
    location: str | None = None
    queries: list[str] | None = None
    work_mode: str | None = None        # "any" / "remote" / "hybrid" / "onsite" ("" or None = saved setting)


# ============================================================
# APP
# ============================================================

def create_app(db_url=None, manager=None, upload_dir=None):
    app = FastAPI(title="Job Portal (Step 1)")
    app.state.engine = None
    app.state.manager = manager or ScrapeManager()
    app.state.upload_dir = Path(upload_dir) if upload_dir else resume_parser.UPLOAD_DIR
    engine_lock = threading.Lock()

    def engine():
        with engine_lock:
            if app.state.engine is None:
                app.state.engine = storage.connect(db_url)
                if not app.state.manager.status()["running"]:
                    storage.mark_stale_runs(app.state.engine)
        return app.state.engine

    # ---------------------------------------------------------------- pages
    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    # ---------------------------------------------------------------- jobs
    @app.get("/api/jobs")
    def list_jobs(date: str = Query("all"), source: str = "", fit: str = "", status: str = "",
                  q: str = "", view: str = "actionable", page: int = 1, page_size: int = storage.PAGE_SIZE):
        try:
            eng = engine()
            return storage.query_jobs(eng, _filters(date, source, fit, status, q, view, _strict(eng)), page, page_size)
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.get("/api/jobs/{job_id}")
    def job_detail(job_id: int):
        job = storage.get_job(engine(), job_id)
        if not job:
            raise HTTPException(404, "Job not found")
        job["segments"] = highlight_segments(job.get("description") or "", storage.load_rules(engine()))
        return job

    @app.patch("/api/jobs/{job_id}")
    def edit_job(job_id: int, update: JobUpdate):
        try:
            job = storage.update_job(engine(), job_id, update.apply_status, update.notes)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if not job:
            raise HTTPException(404, "Job not found")
        job.pop("description", None)
        return job

    @app.get("/api/meta")
    def meta():
        eng = engine()
        return {"kpis": storage.kpis(eng), "sources": storage.list_sources(eng),
                "dates": storage.list_dates(eng), "today": date.today().isoformat(), "db": db.describe(eng),
                "has_resume": storage.active_resume(eng) is not None,
                "has_queries": bool((storage.get_config(eng, "search", {}) or {}).get("queries"))}

    @app.get("/api/export")
    def export(date: str = Query("all"), source: str = "", fit: str = "", status: str = "", q: str = "",
               view: str = "actionable"):
        try:
            eng = engine()
            data, rows = storage.export_excel_bytes(eng, _filters(date, source, fit, status, q, view, _strict(eng)))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        name = f"jobs_{datetime.now():%Y%m%d_%H%M}.xlsx"
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Row-Count": str(rows)})

    # ---------------------------------------------------------------- config
    @app.get("/api/config")
    def get_config():
        eng = engine()
        config = storage.get_all_config(eng)
        config["db"] = db.describe(eng)
        config["gemini_available"] = resume_parser.gemini_available()
        resume = storage.active_resume(eng)
        if resume:
            resume.pop("raw_text", None)
        config["active_resume"] = resume
        return config

    @app.put("/api/config/{key}")
    def put_config(key: str, body: ConfigValue):
        if key not in CONFIG_KEYS:
            raise HTTPException(404, f"Unknown config key: {key}")
        try:
            value = _validate_config(key, body.value)
        except (ValueError, re.error, TypeError) as exc:
            raise HTTPException(400, str(exc))
        return {"key": key, "value": storage.set_config(engine(), key, value)}

    # ---------------------------------------------------------------- resumes
    @app.get("/api/resumes")
    def resumes():
        return storage.list_resumes(engine())

    @app.post("/api/resumes/upload")
    async def upload_resume(file: UploadFile = File(...), use_ai: bool = Form(False),
                            auto_configure: bool = Form(True)):
        data = await file.read()
        if not data.startswith(b"%PDF"):
            raise HTTPException(400, "Please upload a PDF file")
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(400, "PDF is larger than 10 MB")
        path = resume_parser.save_upload(data, file.filename, app.state.upload_dir)
        try:
            parsed = resume_parser.parse_resume(path)
        except Exception as exc:  # noqa: BLE001 - unreadable PDF
            path.unlink(missing_ok=True)
            raise HTTPException(400, f"Could not read this PDF: {exc}")
        ai_note = None
        if use_ai:
            if not resume_parser.gemini_available():
                ai_note = "GEMINI_API_KEY is not configured; used offline parsing only."
            else:
                try:
                    parsed = resume_parser.merge_ai_result(parsed, resume_parser.parse_with_gemini(parsed["raw_text"]))
                    ai_note = "Enhanced with Gemini."
                except Exception as exc:  # noqa: BLE001 - AI is optional, never blocks
                    ai_note = f"Gemini parsing failed ({exc}); used offline parsing only."
        eng = engine()
        resume_id = storage.add_resume(eng, file.filename, path, parsed, activate=True, apply_skills=True)
        resume = storage.get_resume(eng, resume_id)
        resume.pop("raw_text", None)
        configured = {}
        if auto_configure:   # this resume's titles + experience drive the search settings
            configured = storage.configure_from_resume(eng, None, parsed["suggested_queries"],
                                                       parsed.get("experience_years"))
        return {"resume": resume, "suggested_queries": parsed["suggested_queries"],
                "queries_applied": "queries" in configured, "configured": configured, "ai_note": ai_note}

    @app.post("/api/resumes/{resume_id}/activate")
    def activate(resume_id: int, auto_configure: bool = True):
        eng = engine()
        resume = storage.activate_resume(eng, resume_id)
        if not resume:
            raise HTTPException(404, "Resume not found")
        configured = {}
        if auto_configure:
            queries = resume_parser.suggest_queries(resume.get("raw_text") or "", resume["skills"])
            configured = storage.configure_from_resume(eng, None, queries, resume.get("experience_years"))
        resume.pop("raw_text", None)
        return {"resume": resume, "configured": configured}

    @app.get("/api/resumes/{resume_id}/download")
    def download_resume(resume_id: int):
        resume = storage.get_resume(engine(), resume_id)
        if not resume or not Path(resume["file_path"]).exists():
            raise HTTPException(404, "Resume file not found")
        return FileResponse(resume["file_path"], media_type="application/pdf", filename=resume["filename"])

    # ---------------------------------------------------------------- scraping
    @app.post("/api/scrape")
    def start_scrape(request: ScrapeRequest):
        eng = engine()
        try:
            params = runner.resolve_params(eng, request.model_dump())
            app.state.manager.start(eng, params)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        return {"started": True, "params": params}

    @app.post("/api/scrape/stop")
    def stop_scrape():
        if not app.state.manager.status()["running"]:
            return {"stopping": False}
        app.state.manager.stop()
        return {"stopping": True}

    @app.post("/api/browser/login")
    def browser_login():
        try:
            app.state.manager.open_sign_in()
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        return {"opened": True}

    @app.get("/api/scrape/status")
    def scrape_status():
        return app.state.manager.status()

    @app.get("/api/scrape/events")
    async def scrape_events(request: Request, after: int = 0, once: bool = False):
        """Server-Sent Events: each scraper event as JSON; `once=1` returns what is buffered and closes."""
        last = int(request.headers.get("last-event-id") or after)
        manager = app.state.manager

        async def stream():
            nonlocal last
            idle = 0.0
            while True:
                for event in manager.events_after(last):
                    last = event["seq"]
                    yield f"id: {event['seq']}\ndata: {json.dumps(event)}\n\n"
                    idle = 0.0
                if once or await request.is_disconnected():
                    break
                await asyncio.sleep(0.5)
                idle += 0.5
                if idle >= 15:
                    yield ": keep-alive\n\n"
                    idle = 0.0

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ---------------------------------------------------------------- hiring posts
    @app.get("/api/posts")
    def list_posts(date: str = Query("all"), contact: str = "", status: str = "", q: str = "",
                   view: str = "actionable", page: int = 1, page_size: int = storage.PAGE_SIZE):
        try:
            return storage.query_posts(engine(), _post_filters(date, contact, status, q, view), page, page_size)
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.get("/api/posts/meta")
    def posts_meta():
        eng = engine()
        search = storage.get_config(eng, "search", {}) or {}
        return {"kpis": storage.post_kpis(eng), "dates": storage.list_post_dates(eng),
                "today": date.today().isoformat(), "queries": search.get("queries", []),
                "default_total": runner.POSTS_DEFAULT_TOTAL, "ocr": contacts.ocr_available()}

    @app.get("/api/posts/export")
    def export_posts(format: str = "xlsx", date: str = Query("all"), contact: str = "", status: str = "",
                     q: str = "", view: str = "actionable"):
        filters = _post_filters(date, contact, status, q, view)
        stamp = f"{datetime.now():%Y%m%d_%H%M}"
        try:
            if format == "json":
                records = storage.export_posts_json(engine(), filters)
                return Response(json.dumps(records, ensure_ascii=False, indent=2), media_type="application/json",
                                headers={"Content-Disposition": f'attachment; filename="hiring_posts_{stamp}.json"',
                                         "X-Row-Count": str(len(records))})
            if format != "xlsx":
                raise ValueError("format must be xlsx or json")
            data, rows = storage.export_posts_excel_bytes(engine(), filters)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="hiring_posts_{stamp}.xlsx"',
                                 "X-Row-Count": str(rows)})

    @app.post("/api/posts/scrape")
    def start_posts_scrape(request: PostsScrapeRequest):
        eng = engine()
        try:
            params = runner.resolve_posts_params(eng, request.model_dump())
            app.state.manager.start(eng, params, kind="posts")
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        return {"started": True, "params": params}

    @app.get("/api/posts/{post_id}")
    def post_detail(post_id: int):
        post = storage.get_post(engine(), post_id)
        if not post:
            raise HTTPException(404, "Post not found")
        return post

    @app.patch("/api/posts/{post_id}")
    def edit_post(post_id: int, update: PostUpdate):
        try:
            post = storage.update_post(engine(), post_id, update.status, update.notes)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if not post:
            raise HTTPException(404, "Post not found")
        return post

    @app.get("/api/runs")
    def runs(limit: int = 50):
        return storage.list_runs(engine(), limit)

    return app


app = create_app()


def _wait_for_thread(manager, timeout=10):
    """Test helper: wait for a background run to finish."""
    deadline = time.time() + timeout
    while (manager.status()["running"] or manager.status()["browser_open"]) and time.time() < deadline:
        time.sleep(0.05)
