# Setup guide

This guide takes you from a fresh `git clone` to your first list of jobs.

---

## Fastest Way: One-Command Setup & Start

If you don't even have Python installed yet, this single command checks/installs Python 3.11+, creates `venv`, installs all packages + Chromium, and launches the portal:

**Windows (PowerShell or CMD):**
```powershell
git clone https://github.com/hussainvali2003/scrape.git
cd scrape
.\start.bat
```

**Mac / Linux:**
```bash
git clone https://github.com/hussainvali2003/scrape.git
cd scrape
bash start.sh
```

Your browser will open **http://127.0.0.1:8000** automatically. Jump to **[Section 5: First-time use](#5-first-time-use)** below!

---

## Manual Setup (Step-by-Step)

## 1. What you need

- **Python 3.11 or newer**. Check with `python --version` (on Mac/Linux it may be `python3 --version`).
  Get it from [python.org/downloads](https://www.python.org/downloads/). On Windows, tick **"Add Python to PATH"** during install.
- **Git**, to clone the repository.
- About 500 MB of free disk space (for the Chromium browser that Playwright downloads).

You do **not** need Node.js, a database server or any API key.

---

## 2. Get the code and create a virtual environment

```bash
git clone https://github.com/hussainvali2003/scrape.git
cd scrape
python -m venv venv
```

Activate the virtual environment (do this every time you open a new terminal):

| System | Command |
|---|---|
| Windows (PowerShell) | `venv\Scripts\Activate.ps1` |
| Windows (cmd) | `venv\Scripts\activate.bat` |
| Mac / Linux | `source venv/bin/activate` |

Your prompt now starts with `(venv)`.

> Windows tip: if PowerShell says running scripts is disabled, run
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then activate again.

---

## 3. Install the dependencies

```bash
pip install -r requirements.txt
python -m playwright install chromium
```

The second command downloads the Chromium browser used to read job sites.

---

## 4. Start the portal

```bash
python main.py ui --open
```

Your browser opens **http://127.0.0.1:8000**. Leave the terminal window open while you use the app; press `Ctrl+C` there to stop it.

Options: `--port 8080` uses another port, and `--reload` restarts automatically when you edit the code.

---

## 5. First-time use

1. **Upload your resume.** Go to **Setup & Resume** and drop your resume PDF on the upload box.
   Your skills, years of experience and suggested job titles are read from it, offline, in a second.
2. **Check the results.** Remove or add skills (Core / Secondary / Tool) and job titles if needed.
   Set your location, max experience and default sources under **Search Preferences**, then click **Save preferences**.
3. **Find jobs.** Go to **Jobs**, pick your sources (LinkedIn, Naukri, Google Jobs) and click **Find Jobs**.
   A Chromium window opens and the progress bar shows how many new jobs were found.
4. **Sign in to LinkedIn once.** The first time, LinkedIn asks you to sign in. A yellow banner appears in the
   portal; sign in inside the Chromium window and the search continues automatically. Your session is saved
   locally in `browser_profile/`, so you only do this once. Google may occasionally show an "unusual traffic"
   check: solve it in the same window.
5. **Work through the list.** Click **Apply ↗** to open a job, **✓** to mark it applied, **✕** to skip it,
   or **JD** to read the job description with your skills highlighted. **Export Excel** downloads the current list.

Your data stays on your computer: jobs in `output/jobs.db`, resumes in `uploads/resumes/`.
None of it is committed to git.

---

## 6. Command line (optional)

Everything also works without the UI, using the same database:

```bash
python main.py scrape --sources naukri --total 20 --days 3   # one search
python main.py status                                         # counts per source / fit / status
python main.py export                                         # writes output/jobs.xlsx
```

---

## 7. Optional: MySQL instead of SQLite

SQLite needs no setup. To use MySQL, create an empty database, then:

```bash
cp .env.example .env        # Windows: copy .env.example .env
```

Edit `.env` and set **either** one line:

```
DB_URL=mysql+pymysql://jobs_user:your_password@127.0.0.1:3306/jobs?charset=utf8mb4
```

**or** the separate values `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASSWORD`, `MYSQL_DATABASE`.
Restart `python main.py ui`; tables are created automatically, and the header shows **MySQL Connected**.
(Jobs already in SQLite are not copied over.)

## 8. Optional: AI resume parsing (Gemini)

The offline parser handles most resumes. For unusual layouts, add a Google Gemini API key to `.env`:

```
GEMINI_API_KEY=your_key_here
```

Restart, then tick **Also use Gemini when I upload a resume** under **Setup & Resume → Advanced Settings**.
The AI is called only once per upload, never per job, and the app works fully without it.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `python` not found | Use `python3`, or reinstall Python with "Add to PATH" ticked. |
| `Executable doesn't exist` (Playwright) | Run `python -m playwright install chromium`. |
| Port 8000 already in use | `python main.py ui --open --port 8080` |
| "A scrape is already running" | Only one search runs at a time (the browser profile can be used by one window). Click **Stop** or wait. |
| Excel export "is it open in Excel?" | Close `output/jobs.xlsx` in Excel and export again. |
| Start completely fresh | Stop the app and delete the `output/` folder (jobs + settings) and `uploads/` (resumes). |

Run the tests with `python -m pytest`.
