"""Job scraper web portal: single CLI entry point.

  python main.py ui      [--host 127.0.0.1] [--port 8000] [--reload] [--open]
  python main.py scrape  [--total 50] [--days 1] [--exp 2] [--location India]
                         [--sources linkedin naukri google] [--queries ...] [--dry-run]
  python main.py export
  python main.py status
  python main.py apply   --source naukri --limit 10 [--all-sources] [--auto-submit] [--dry-run]   (Step 2)

Scrape defaults come from the database config (editable in the UI, seeded with neutral defaults).
Database: MySQL when DB_URL / MYSQL_* are set (env or .env), else SQLite output/jobs.db.
"""

import argparse
import asyncio
import sys
from datetime import date

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

from core import db, storage  # noqa: E402
from scrapers.runner import SOURCES, next_quota, resolve_params, run_scrape  # noqa: E402,F401

APPLY_SOURCES = ["linkedin", "naukri", "google"]


# ============================================================
# SCRAPE / EXPORT / STATUS
# ============================================================

def cmd_scrape(args):
    engine = storage.connect()
    params = resolve_params(engine, {
        "total": args.total, "days": args.days, "exp": args.exp, "location": args.location,
        "sources": args.sources, "queries": args.queries,
    })
    print(f"Scrape: total={params['total']} days={params['days']} exp<={params['exp']} "
          f"location={params['location']} sources={params['sources']}"
          f"{' DRY RUN (nothing written)' if args.dry_run else ''}")
    print(f"Queries: {params['queries']}")
    try:
        summary = asyncio.run(run_scrape(engine, params, dry_run=args.dry_run))
        print(f"\nRun {summary['status']}: {summary['by_source']} "
              f"(total {summary['saved']}/{params['total']}, {summary['filtered']} filtered)")
    except KeyboardInterrupt:
        print("\nInterrupted. Jobs saved so far are kept in the database.")
    if not args.dry_run:
        storage.safe_export(engine)
    print_status(engine)


def cmd_export(args):
    storage.safe_export(storage.connect())


def print_status(engine):
    counts = storage.status_counts(engine)
    info = db.describe(engine)
    print(f"\n===== {info['backend']} ({info['url']}) =====")
    print(f"{counts['total']} jobs remembered | today ({date.today()}): "
          f"{counts['today_total']} scraped, {counts['today_new']} new & relevant")
    print(f"Rows in jobs.xlsx 'Jobs' sheet: {counts['sheet_rows']}")
    for column, title in (("source", "By source"), ("resume_fit", "By resume fit"),
                          ("apply_status", "By status")):
        print(f"\n{title}:")
        for value, n in counts[column]:
            print(f"  {value:<22} {n:>5}")
    print(f"\nReady to apply (NEW + eligible + strong/good fit): "
          f"{len(storage.apply_queue(engine, limit=1_000_000))}")


def cmd_status(args):
    print_status(storage.connect())


# ============================================================
# WEB UI
# ============================================================

def cmd_ui(args):
    import threading
    import webbrowser

    import uvicorn

    url = f"http://{args.host}:{args.port}"
    print(f"Job portal UI on {url}  (Ctrl+C to stop)")
    if args.open:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("web.app:app", host=args.host, port=args.port, reload=args.reload)


# ============================================================
# APPLY (Step 2, unchanged behaviour)
# ============================================================

async def run_apply(engine, profile, jobs, auto_submit):
    from playwright.async_api import async_playwright

    from apply import assistant
    from core.browser import launch_context

    async with async_playwright() as playwright:
        context, page = await launch_context(playwright)
        try:
            return await assistant.run(page, engine, jobs, profile, auto_submit)
        finally:
            await context.close()


def cmd_apply(args):
    from apply.assistant import PROFILE_FILE, load_profile

    if not PROFILE_FILE.exists():
        print("Step 2 (apply) needs your answers in profile.json: copy profile.example.json to profile.json "
              "and fill it in. Step 1 (python main.py ui / scrape) does not need it.")
        return
    profile = load_profile()
    engine = storage.connect()
    sources = None if args.all_sources else [args.source]
    cap = int(profile.get("apply", {}).get("max_applies", 10))
    limit = min(args.limit, cap)
    if args.limit > cap:
        print(f"Limit capped at max_applies={cap} (change it in profile.json).")
    jobs = storage.apply_queue(engine, sources, limit)
    print(f"{len(jobs)} job(s) in the apply queue for {', '.join(sources or ['all sources'])}:")
    for job in jobs:
        print(f"  #{job['id']:<5} {job['match_score']:>3}%  [{job['source']}] {job['title']} | {job['company']}")
    if args.dry_run or not jobs:
        print("Dry run: nothing opened, nothing submitted." if args.dry_run else "Nothing to apply to.")
        return
    try:
        summary = asyncio.run(run_apply(engine, profile, jobs, args.auto_submit))
        print(f"\nApply summary: {summary}")
    except KeyboardInterrupt:
        print("\nInterrupted. Statuses recorded so far are kept.")
    storage.safe_export(engine)


# ============================================================
# CLI
# ============================================================

def build_parser():
    parser = argparse.ArgumentParser(description="Job scraper web portal (Step 1) + assisted apply (Step 2).")
    sub = parser.add_subparsers(dest="command", required=True)

    ui = sub.add_parser("ui", help="Start the web UI (FastAPI + uvicorn)")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=8000)
    ui.add_argument("--reload", action="store_true", help="Auto-reload on code changes (development)")
    ui.add_argument("--open", action="store_true", help="Open the UI in your default browser")
    ui.set_defaults(func=cmd_ui)

    scrape = sub.add_parser("scrape", help="Scrape jobs into the database and output/jobs.xlsx")
    scrape.add_argument("--total", type=int, help="Relevant new jobs to collect across sources (default 50)")
    scrape.add_argument("--days", type=int, help="Freshness window in days (default 1)")
    scrape.add_argument("--exp", type=int, help="Max required experience in years (default 2)")
    scrape.add_argument("--location", help='Search location (default "India")')
    scrape.add_argument("--sources", nargs="+", choices=SOURCES,
                        help="Sources in run order (default: linkedin naukri google)")
    scrape.add_argument("--queries", nargs="+", help="Override the configured search queries")
    scrape.add_argument("--dry-run", action="store_true", help="Scrape and print; write nothing")
    scrape.set_defaults(func=cmd_scrape)

    export = sub.add_parser("export", help="Regenerate output/jobs.xlsx from the database")
    export.set_defaults(func=cmd_export)

    status = sub.add_parser("status", help="Print today's and total counts")
    status.set_defaults(func=cmd_status)

    apply = sub.add_parser("apply", help="Assisted apply to the best NEW eligible jobs (Step 2)")
    group = apply.add_mutually_exclusive_group(required=True)
    group.add_argument("--source", choices=APPLY_SOURCES, help="Only this source")
    group.add_argument("--all-sources", action="store_true", help="All sources")
    apply.add_argument("--limit", type=int, default=10, help="Max applications this run (capped by max_applies)")
    apply.add_argument("--auto-submit", action="store_true",
                       help="Click Submit without asking first (CAPTCHAs/unknown questions still pause)")
    apply.add_argument("--dry-run", action="store_true", help="Only list the jobs that would be opened")
    apply.set_defaults(func=cmd_apply)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
