"""Shared Playwright helpers: one persistent Chromium context + clean pause/resume.

Reuses the local browser_profile/ directory (git-ignored), so existing
LinkedIn / Naukri sign-ins are kept. Only ONE context may use the profile at a
time, so scrapers and the apply assistant run sequentially in a single context.

On any login wall / checkpoint / CAPTCHA we never try to bypass it: we raise
AccessRestricted, the caller pauses, and the user solves it in the visible window.
"""

import asyncio
from pathlib import Path

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

BASE_DIR = Path(__file__).resolve().parent.parent
PROFILE_DIR = BASE_DIR / "browser_profile"

BLOCK_URLS = ["checkpoint", "authwall", "/login", "captcha", "/uas/", "challenge", "google.com/sorry/"]

BLOCK_TEXTS = [
    "unusual activity",
    "security verification",
    "let's do a quick security check",
    "verify you're not a robot",
    "verify you are human",
    "you've reached the weekly limit",
    "temporarily restricted",
    "access denied",
    "unusual traffic from your computer network",
]

CAPTCHA_FRAME_SELECTOR = (
    'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], '
    'iframe[src*="challenges.cloudflare.com"], iframe[title*="captcha" i]'
)


class AccessRestricted(Exception):
    """Raised when a site shows a login wall, checkpoint or CAPTCHA."""


async def launch_context(playwright, headless=False):
    """Open the persistent Chromium context. Returns (context, first_page)."""
    context = await playwright.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE_DIR),
        headless=headless,
        viewport={"width": 1366, "height": 900},
        args=["--start-maximized"],
    )
    page = context.pages[0] if context.pages else await context.new_page()
    return context, page


SIGN_IN_PAGES = {
    "LinkedIn": "https://www.linkedin.com/login",
    "Naukri": "https://www.naukri.com/nlogin/login",
}


async def open_sign_in_browser(on_status=None, timeout_s=1800, launch=None):
    """Open the persistent profile on the LinkedIn + Naukri sign-in pages and wait for the user.

    The user signs in (cookies are saved in browser_profile/) and closes the window;
    the browser is closed automatically after `timeout_s`. Never fills in credentials.
    """
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        context, page = await (launch or launch_context)(playwright)
        closed = asyncio.Event()
        context.on("close", lambda *_: closed.set())
        try:
            for index, (site, url) in enumerate(SIGN_IN_PAGES.items()):
                tab = page if index == 0 else await context.new_page()
                try:
                    await tab.goto(url, wait_until="domcontentloaded")
                except Exception as exc:  # noqa: BLE001 - a slow site must not block the other tab
                    print(f"[{site}] could not open sign-in page: {exc}")
            await page.bring_to_front()
            await _notify(on_status, "browser_opened",
                          "Sign-in browser open: sign in to LinkedIn and Naukri, then close the window.")
            try:
                await asyncio.wait_for(closed.wait(), timeout_s)
            except asyncio.TimeoutError:
                pass
        finally:
            if not closed.is_set():
                await context.close()
    await _notify(on_status, "browser_closed", "Sign-in browser closed. Your sign-ins are saved for future searches.")


async def check_access(page, site="site"):
    """Raise AccessRestricted if the page is a checkpoint / login wall / security notice."""
    url = page.url.lower()
    if any(word in url for word in BLOCK_URLS):
        raise AccessRestricted(f"{site} access restriction detected: {page.url}")
    try:
        body = (await page.locator("body").inner_text(timeout=5000)).lower()
    except PlaywrightTimeoutError:
        return
    for word in BLOCK_TEXTS:
        if word in body:
            raise AccessRestricted(f"{site} security notice detected: {word}")


async def has_captcha(page):
    """True if a visible CAPTCHA / Turnstile widget is on the page."""
    frames = page.locator(CAPTCHA_FRAME_SELECTOR)
    count = await frames.count()
    for i in range(count):
        if await frames.nth(i).is_visible():
            return True
    return False


def pause_for_user(message):
    """Block until the user presses ENTER in the terminal. Returns what they typed."""
    print(f"\n>>> PAUSED: {message}")
    return input(">>> Resolve it in the browser window, then press ENTER here to continue... ").strip()


class StopRequested(Exception):
    """Raised when the user pressed Stop while the scraper was waiting."""


async def _notify(on_status, event, message):
    """Call a sync or async status callback (UI); no-op without one."""
    if on_status is None:
        return
    result = on_status(event, message)
    if hasattr(result, "__await__"):
        await result


async def _is_access_clear(page, site):
    try:
        await check_access(page, site)
        return True
    except AccessRestricted:
        return False


async def _poll_until(page, is_clear, timeout_s, stop_event=None, interval_s=3):
    """Re-check every few seconds until is_clear() is True (user acted in the browser)."""
    for _ in range(max(1, int(timeout_s / interval_s))):
        if stop_event is not None and stop_event.is_set():
            raise StopRequested("stopped while waiting for the user")
        await page.wait_for_timeout(interval_s * 1000)
        if await is_clear():
            return
    raise AccessRestricted(f"not resolved within {timeout_s}s")


async def wait_for_user(page, site, message, is_clear, on_status=None, stop_event=None, timeout_s=600):
    """Ask the user to act in the visible browser (sign in / solve a check), then continue.

    UI mode (on_status given): emit an "action_required" event and poll the browser;
    never blocks on input(). CLI mode: terminal ENTER prompt, falling back to polling
    when there is no interactive stdin.
    """
    print(f"\n[{site}] ACTION REQUIRED: {message}", flush=True)
    if on_status is not None:
        await _notify(on_status, "action_required", f"{site}: {message}")
        await _poll_until(page, is_clear, timeout_s, stop_event)
        await _notify(on_status, "action_cleared", f"{site}: resolved, continuing")
        return
    while True:
        try:
            pause_for_user(f"{site}: {message}")
        except EOFError:
            print(f"[{site}] No terminal input; waiting up to {timeout_s // 60} min for it to be "
                  "solved in the browser...", flush=True)
            await _poll_until(page, is_clear, timeout_s, stop_event)
            return
        if await is_clear():
            return
        print(f"[{site}] Still not resolved.")


async def wait_until_clear(page, site, error, on_status=None, stop_event=None, timeout_s=600):
    """After AccessRestricted: let the user solve the check, continue once the page is clear."""
    await wait_for_user(page, site, f"complete the security check in the browser ({error})",
                        lambda: _is_access_clear(page, site), on_status, stop_event, timeout_s)
