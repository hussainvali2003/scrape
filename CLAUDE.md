# JobHunt — Simple Job Scraper Web Portal (Step 1)

## 1. Goal of This Cleanup & UI Redesign
Make this repository **clean, simple, modern, and 100% ready for anyone to `git clone` and use freshly** — with **zero personal data**, **zero unused/legacy code**, a **much cleaner, uncluttered UI**, and **simple setup docs (`SETUP.md`, `README.md`, `requirements.txt`)**.

### Strict Boundaries
- **Step 1 ONLY**: Scraping (`LinkedIn`, `Naukri`, `Google Jobs`), resume upload/parsing, date-wise viewing/filtering, and Excel export.
- **No personal data in the repo**: Remove all personal details (name, email, phone, links, personal resume PDF, local scraped DB/Excel, saved browser session). A fresh clone must start completely clean with generic defaults until the user uploads their own resume in the UI.
- **Keep `apply/assistant.py` untouched** (or remove unused ATS/Step-2 UI clutter from Step 1 screens).

---

## 2. Clean Repository Structure (Remove Unused & Local Files)

### Files & Folders to Remove
- **Personal files**: any personal resume `*.pdf`, `profile.json`
- **Legacy / unused code**: `linkdin.py`, `companies.json`, `scrapers/ats_portals.py`, `tests/test_ats_portals.py` (and remove `"ats"` from `runner.py` / `main.py` / UI so the portal focuses cleanly on `LinkedIn`, `Naukri`, and `Google Jobs`).
- **Local runtime data** (so the workspace matches a fresh GitHub clone): `output/`, `uploads/`, `browser_profile/`, `.idea/`, `__pycache__/`, `.pytest_cache/`, `.env`.

### Target Clean Repo Layout
```text
scrap/
├── CLAUDE.md
├── README.md                     # Quick overview + 4-step quickstart
├── SETUP.md                      # Beginner-friendly step-by-step setup guide for fresh clones
├── requirements.txt              # Exact pip dependencies
├── .env.example                  # Optional MySQL & Gemini config
├── .gitignore                    # Excludes browser_profile/, output/, uploads/, .env, profile.json, *.pdf, caches
├── profile.example.json          # Generic template (NO real personal info)
├── main.py                       # CLI: ui, scrape, export, status (+ apply)
├── core/
│   ├── __init__.py
│   ├── db.py                     # SQLAlchemy engine (MySQL if configured, else SQLite output/jobs.db)
│   ├── storage.py                # Clean DB seeding (neutral defaults, no hardcoded resume PDF) + SeenCache + Excel export
│   ├── matcher.py                # Dynamic experience/title/skill matcher (no personal names/comments)
│   ├── resume_parser.py          # Offline PDF parser (pypdf) + optional Gemini on upload
│   └── browser.py                # Shared Playwright persistent context + non-blocking UI security-check polling
├── scrapers/
│   ├── __init__.py
│   ├── runner.py                 # Shared scrape runner (linkedin, naukri, google)
│   ├── linkedin.py               # Fast split-pane LinkedIn scraper
│   ├── naukri.py                 # Fast card-first Naukri scraper
│   └── google_jobs.py            # Google Jobs (udm=8) scraper
├── apply/
│   ├── __init__.py
│   └── assistant.py              # Kept intact for future Step 2
├── web/
│   ├── __init__.py
│   ├── app.py                    # FastAPI server + SSE live progress + PDF/Excel downloads
│   └── static/
│       └── index.html            # Redesigned clean, simple, uncluttered 3-tab UI
└── tests/                        # Unit + API tests (use temp/generated PDF fixtures, never personal files)
```

---

## 3. UI Redesign (`web/static/index.html`) — Simple, Clean, Uncluttered

Redesign the UI to feel like a **modern, calm, easy-to-use job board** instead of a dense admin/debug screen:

### General Look & Navigation
- Clean top header: **`JobHunt`** brand + 3 pill tabs (**`Jobs`**, **`Setup & Resume`**, **`History`**) + subtle DB status pill (`SQLite Ready` / `MySQL Connected`).
- **First-run empty state** (when no resume & 0 jobs exist): Show a clean 2-step welcome card (`1. Upload your Resume PDF` → `2. Click Find Jobs`) with a button straight to Setup.

### Tab 1: `Jobs` (Default Home)
- **Compact Scrape Card**:
  - Single clean primary row: Source pills/checkboxes (`LinkedIn`, `Naukri`, `Google Jobs`), `Jobs` (`50`), `Posted` (`Past 24h` / `3 Days` / `7 Days`), and a clear **`Find Jobs`** button (turns into **`Stop`** while running).
  - Tuck `Max Exp (yrs)`, `Location`, and `Custom Queries` behind a small **`⚙ More options`** toggle so the bar stays clean.
  - When running, show a sleek progress bar + current source + `saved / target` + small `Show log` toggle. Keep the prominent yellow alert banner when a browser verification needs manual solving.
- **KPI Strip**: 4 clean minimal stat cards (`Today's New`, `Strong Match`, `To Review`, `Applied`).
- **Simple Filter Bar**:
  - `Date` (`All`, `Today`, `Yesterday`, `Pick date`), `Source`, `Status` (`To Review (NEW)`, `Applied`, `Skipped`, `All`), `Search` input, and **`Export Excel`** button.
  - Tuck `Fit` and `Include filtered` inside a small `More filters` popover/toggle so there aren't 6 dropdowns side-by-side.
- **Clean Readable Job List (max 6 columns, no cramped 11-column spreadsheet)**:
  1. `Match` — Score + clean badge (`89% Strong` green / `61% Good` amber)
  2. `Role & Company` — Clickable **Job Title** on line 1, muted `Company · Location` on line 2 (plus tiny `check JD` pill if experience wasn't stated)
  3. `Source` — Clean badge (`Naukri`, `LinkedIn`, `Google · Indeed`) + `Posted` & `Direct` / `Easy Apply` subtext
  4. `Date` — Short `YYYY-MM-DD`
  5. `Skills` — Top 4 matched skill pills + `+N` if more
  6. `Actions` — **`Apply ↗`** button, quick **`✓`** (Mark Applied) and **`✕`** (Skip) icon buttons, and **`JD`** button (opens the slide-over drawer with highlighted skills).

### Tab 2: `Setup & Resume` (Simple 2-Card Layout)
- **Card 1 — Your Resume**:
  - Drag-and-drop PDF upload + active resume pill (`Download` link, extracted experience years).
  - Clean skill chips (easy `+ Add skill` with `Core / Secondary / Tool` selector, `×` to remove).
- **Card 2 — Search Preferences**:
  - Target job titles (chips), Default Location, Max Experience (yrs), Freshness, and Default Sources (`LinkedIn`, `Naukri`, `Google Jobs`).
- **Collapsed `<details> Advanced Settings`** (closed by default so beginners aren't overwhelmed):
  - Excluded title keywords (`Senior`, `AVP`, `Trainer`, etc.), Off-stack keywords, Ignored Google boards, Optional AI resume toggle (`GEMINI_API_KEY` note), and MySQL setup info.
  - **Do NOT render the 20-field Step 2 `Candidate details` form in this UI** (keep backend config key harmlessly if needed, or omit from UI until Step 2).

### Tab 3: `History`
- Clean minimal list of past runs (date/time, sources, saved vs filtered counts, status badge).

---

## 4. Generic Seeding & Zero Personal Data
- `core/storage.py`:
  - Remove any hardcoded personal resume filename or personal defaults.
  - Seed neutral generic search defaults (`queries`: `["Software Engineer", "Backend Developer"]` or generic Java/Python-agnostic starter until a resume is uploaded, or read `profile.json` ONLY if user creates it locally from `profile.example.json`). Better yet: seed generic starter defaults (`queries`: `["Backend Developer", "Software Engineer"]`, `location`: `"India"`, `total_jobs`: `50`, `freshness_days`: `1`, `max_experience_years`: `2`, `sources`: `["linkedin", "naukri", "google"]`, `skills`: generic empty/starter or populated automatically as soon as they upload their resume PDF!).
  - Keep `DEFAULT_RESUME = None` so a fresh clone starts cleanly with **0 resumes** and invites the user to upload theirs in Tab 2!
- `profile.example.json`: generic placeholder values only (`"Your Name"`, `"you@example.com"`, etc.).

---

## 5. Setup Documentation (`requirements.txt`, `SETUP.md`, `README.md`)
- **`requirements.txt`**: Pin/list all packages needed to run Step 1 cleanly on Windows/Mac/Linux (`fastapi`, `uvicorn[standard]`, `python-multipart`, `sqlalchemy`, `pymysql`, `pypdf`, `httpx`, `openpyxl`, `playwright`, `pytest`). Note: avoid requiring `pandas` if `openpyxl` alone already handles Excel export!
- **`SETUP.md`**: Crystal-clear, beginner-friendly guide for anyone who clones from GitHub:
  1. Prerequisites (Python 3.11+, Google Chrome/Chromium).
  2. Clone repo & create virtual environment (`python -m venv venv`, activate).
  3. Install dependencies (`pip install -r requirements.txt` & `playwright install chromium`).
  4. Start the portal (`python main.py ui --open`).
  5. First-time usage (upload your resume PDF → review extracted skills & job titles → go to **Jobs** and click **Find Jobs** → sign in to LinkedIn once if prompted).
  6. Optional: how to switch to MySQL (`.env`) or enable Gemini resume parsing.
- **`README.md`**: Clean overview, features, and link to `SETUP.md`.

---

## 6. Verification Standards
1. Run `python -m py_compile` on all Python files.
2. Run `python -m pytest` (generate a synthetic test PDF in `tmp_path` instead of relying on any personal PDF file).
3. Test FastAPI endpoints with `TestClient` against a temporary DB (do NOT leave `output/jobs.db`, `uploads/`, or `browser_profile/` created in the workspace!).
4. Verify `git status` shows ONLY clean project files with zero personal data, zero local `output/`/`uploads/`/`browser_profile/`, and zero unused legacy files.

---

## 7. Browser Sign-In & Filter Fixes (Post-Live-Test)
1. **Fix LinkedIn False "Signed In" Loop (`scrapers/linkedin.py`)**:
   - LinkedIn's signed-out `/jobs/search/` page loads without `/login` in the URL, causing `_signed_in_anywhere` to return `True` after 3 seconds and scrape `0 cards` across all queries.
   - Fix:
     - Check LinkedIn sign-in **once** at the start of `linkedin.scrape()` (`ensure_signed_in`), plus recover cleanly if signed out mid-run.
     - Check actual authentication using the **`li_at` cookie** in `page.context.cookies("https://www.linkedin.com")` (plus `looks_signed_in(page)` / `SEARCH_BOX` visible), and ensure URL is not `/login`, `/checkpoint`, `/uas/`, `authwall`, or `challenge`.
     - When not signed in, navigate directly to `https://www.linkedin.com/login` before calling `ctx.wait_for_user(...)` so the user sees the LinkedIn sign-in screen immediately and the yellow UI banner stays visible until login (and any verification) actually completes.
2. **Naukri & Browser Sign-In Helper (`web/app.py` + `web/static/index.html`)**:
   - Naukri works signed-out for scraping, and pauses cleanly if a login/CAPTCHA wall appears (`check_access`).
   - Add a simple **"Browser Accounts"** box in **Setup & Resume** (one **"Open Browser to Sign In"** button -> opens `browser_profile/` to `linkedin.com/login` and `naukri.com/nlogin/login` when no scrape is running so users can log in once upfront without confusion). Block/reject if a scrape is currently running (`409`).
3. **Title Filter Polish (`core/matcher.py`)**:
   - Add `"dot net"` and `"dotnet"` to `DEFAULT_OFF_STACK_KEYWORDS` (so titles like `"Dot NET Core Developer"` are skipped without opening).

---

## 8. Universal Resume Parsing, Dynamic Matching & Pagination Fixes

1. **Universal Offline Resume Parser (`core/resume_parser.py`)**:
   - Use **PyMuPDF (`fitz`)** (or `pdfplumber`, with `pypdf` fallback) to extract clean, reading-order text from single-column and multi-column PDF resumes. Add the library to `requirements.txt`.
   - Expand `SKILL_LEXICON` across **all major roles**, not just software devs:
     - Software / Backend / Fullstack / Frontend / Mobile / Cloud / DevOps
     - **SAP / ERP / CRM**: `SAP`, `SAP S/4HANA`, `SAP FICO`, `SAP MM`, `SAP SD`, `SAP PP`, `SAP WM/EWM`, `SAP HCM / SuccessFactors`, `SAP ABAP`, `SAP BTP`, `SAP Ariba`, `SAP Functional`, `Salesforce`, `ServiceNow`, `Workday`, `Oracle ERP`, `Dynamics 365`, `Pega`, `Guidewire`
     - **Data / BI / Analytics**: `Power BI`, `Tableau`, `Excel`, `SQL Server`, `ETL`, `Snowflake`, `Databricks`, `Spark`, `Pandas`, `Data Modeling`, `Machine Learning`
     - **QA / Testing**: `Selenium`, `Playwright`, `Cypress`, `Manual Testing`, `Automation Testing`, `API Testing`, `JMeter`, `Appium`, `TestNG`, `SDET`
     - **Product / BA / Design**: `Business Analysis`, `Requirements Gathering`, `UAT`, `Figma`, `UI/UX`, `Jira`
   - **Section-based fallback skill extraction**: Parse the resume's `Skills` / `Technical Skills` / `Core Competencies` / `Tools` section directly (splitting on commas, pipes, bullets) so even niche skills not in `SKILL_LEXICON` are extracted cleanly (at weight `2`), and never lost.
   - **Domain-agnostic `suggest_queries(text, skills)`**:
     - Detect job titles from the headline **and** recent experience entries (not only coding languages/frameworks).
     - Support ERP/SAP (`"SAP FICO Consultant"`, `"SAP Functional Consultant"`), QA (`"QA Automation Engineer"`, `"SDET"`), Data (`"Data Analyst"`, `"Power BI Developer"`), DevOps, Frontend, Mobile, and Backend roles automatically.

2. **Dynamic Per-Person Configuration on Upload (`web/app.py`, `core/storage.py`, `core/matcher.py`)**:
   - When a resume PDF is uploaded (with `auto_configure=true`, default on) or activated in the UI:
     - Replace `app_config["skills"]` with the parsed skills.
     - Update `search.queries` with `suggested_queries` (when non-empty).
     - Update `search.max_experience_years` from extracted `experience_years` (rounded cleanly, e.g., `0`..`15`).
     - Adjust `filters.skip_title_keywords` cleanly if `experience_years >= 4` (do not force-skip `senior` / `lead` when the candidate themselves has 4+ years experience).
   - Ensure `MatchRules` removes from `off_stack` any keyword matching the active user's extracted skills (so an SAP resume never blocks `"SAP"` titles, a QA resume never blocks `"QA"`/`"Testing"` titles, and a Data Analyst resume never blocks `"Data Analyst"` titles).
   - Make `scrapers/linkedin.py` apply `f_E` conditionally (omit `f_E=2,3` when configured `exp > 3`) so mid/senior profiles also search accurately.

3. **Pagination & UI Polish (`core/storage.py`, `web/static/index.html`)**:
   - Default `PAGE_SIZE = 20` (instead of 50) and support `page_size` selector (`20`, `50`, `100`) in the UI (`GET /api/jobs?...&page_size=20`).
   - Clamp `page` in `storage.query_jobs()` (`page = min(page, pages)`) so changing filters or marking the last item on page 2 never leaves the user on an empty page `2 of 1`.
   - Render numbered page buttons (`1`, `2`, `3`...) alongside `‹ Prev` / `Next ›`, disable hover/pointer when disabled, and scroll smoothly to the top of the job list on page change.
   - Add an `Auto-apply extracted titles & experience to search settings` checkbox on resume upload, plus a compact saved-resumes switcher (if >1 resume uploaded) so switching profiles takes 1 click.

4. **Verification**:
   - Add pytest tests for multi-domain resume parsing (SAP Functional Consultant, QA, Data Analyst, and multi-column/section fallback), dynamic `MatchRules` for non-Java profiles, `query_jobs` page clamping + `page_size`, and `POST /api/resumes/upload` auto-configuration.
   - Run `python -m py_compile` and `python -m pytest` and confirm UI JS syntax is valid.
