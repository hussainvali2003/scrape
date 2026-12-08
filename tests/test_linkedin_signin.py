"""LinkedIn sign-in detection (li_at cookie + URL) and the login wait flow, with a fake page (no browser)."""
import asyncio

import pytest

from core.browser import AccessRestricted, StopRequested
from scrapers import linkedin

SIGNED_OUT_SEARCH = "https://www.linkedin.com/jobs/search/?keywords=Java&location=India"
LI_AT = {"name": "li_at", "value": "AQEDATok...", "domain": ".www.linkedin.com"}
OTHER = [{"name": "bcookie", "value": "v=2&abc", "domain": ".linkedin.com"},
         {"name": "lang", "value": "v=2&lang=en-us", "domain": ".linkedin.com"}]


class FakeContext:
    def __init__(self, cookies):
        self.jar = list(cookies)
        self.asked = []

    async def cookies(self, url):
        self.asked.append(url)
        return list(self.jar)


class FakeBody:
    async def inner_text(self, timeout=None):
        return "Jobs you may be interested in"


class FakePage:
    def __init__(self, url, cookies=()):
        self.url = url
        self.context = FakeContext(cookies)
        self.visited = []

    async def goto(self, url, wait_until=None):
        self.visited.append(url)
        self.url = url

    def locator(self, selector):
        return FakeBody()


class FakeCtx:
    """Records events; wait_for_user simulates the user signing in (or not) in the browser."""

    def __init__(self, page, user_signs_in=True):
        self.page, self.user_signs_in = page, user_signs_in
        self.events, self.prompts = [], []

    async def emit(self, event, message, **data):
        self.events.append((event, message))

    async def wait_for_user(self, page, site, message, is_clear):
        self.prompts.append((page.url, message))
        assert await is_clear() is False                    # still on the login page: keep waiting
        if not self.user_signs_in:
            raise AccessRestricted("not resolved within 600s")
        page.url = "https://www.linkedin.com/checkpoint/challenge/123"   # verification step
        page.context.jar.append(LI_AT)
        assert await is_clear() is False                    # cookie alone is not enough on a checkpoint
        page.url = "https://www.linkedin.com/feed/"
        assert await is_clear() is True

    def stopped(self):
        return False


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ pure helpers

@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/login", "https://www.linkedin.com/login?fromSignIn=true",
    "https://www.linkedin.com/checkpoint/lg/login-submit", "https://www.linkedin.com/uas/login",
    "https://www.linkedin.com/authwall?trk=x", "https://www.linkedin.com/checkpoint/challenge/abc",
    "https://www.linkedin.com/signup/cold-join",
])
def test_auth_urls(url):
    assert linkedin.is_auth_url(url)


@pytest.mark.parametrize("url", [SIGNED_OUT_SEARCH, "https://www.linkedin.com/feed/",
                                 "https://www.linkedin.com/jobs/search-results/?currentJobId=1"])
def test_normal_urls(url):
    assert not linkedin.is_auth_url(url)


def test_session_cookie():
    assert linkedin.has_session_cookie(OTHER + [LI_AT])
    assert not linkedin.has_session_cookie(OTHER)
    assert not linkedin.has_session_cookie([{"name": "li_at", "value": ""}])     # cleared on logout
    assert not linkedin.has_session_cookie([])


# ------------------------------------------------------------------ is_signed_in

def test_signed_out_jobs_page_is_not_signed_in():
    """The bug: /jobs/search/ loads signed out without /login in the URL."""
    page = FakePage(SIGNED_OUT_SEARCH, OTHER)
    assert run(linkedin.is_signed_in(page)) is False
    assert page.context.asked == ["https://www.linkedin.com"]


def test_signed_in_needs_cookie_and_normal_url():
    assert run(linkedin.is_signed_in(FakePage(SIGNED_OUT_SEARCH, OTHER + [LI_AT]))) is True
    assert run(linkedin.is_signed_in(FakePage("https://www.linkedin.com/login", [LI_AT]))) is False
    assert run(linkedin.is_signed_in(FakePage("https://www.linkedin.com/checkpoint/x", [LI_AT]))) is False


# ------------------------------------------------------------------ login flow

def test_ensure_signed_in_opens_login_page_and_waits_until_really_signed_in():
    page = FakePage(SIGNED_OUT_SEARCH, OTHER)
    ctx = FakeCtx(page)
    run(linkedin.ensure_signed_in(page, ctx))
    assert page.visited == [linkedin.LOGIN_URL]                 # login screen shown immediately
    assert ctx.prompts and ctx.prompts[0][0] == linkedin.LOGIN_URL
    assert run(linkedin.is_signed_in(page)) is True


def test_ensure_signed_in_does_nothing_when_signed_in():
    page = FakePage("https://www.linkedin.com/feed/", [LI_AT])
    ctx = FakeCtx(page)
    run(linkedin.ensure_signed_in(page, ctx))
    assert page.visited == [] and ctx.prompts == []


def test_open_search_signs_in_then_reopens_the_search():
    page = FakePage("about:blank", OTHER)
    ctx = FakeCtx(page)
    run(linkedin.open_search(page, SIGNED_OUT_SEARCH, ctx))
    assert page.visited == [SIGNED_OUT_SEARCH, linkedin.LOGIN_URL, SIGNED_OUT_SEARCH]
    assert page.url == SIGNED_OUT_SEARCH and len(ctx.prompts) == 1


def test_scrape_checks_sign_in_once_up_front():
    page = FakePage("about:blank", OTHER)
    ctx = FakeCtx(page)
    assert run(linkedin.scrape(page, ctx, [], 5)) == 0
    assert page.visited == [linkedin.LOGIN_URL] and len(ctx.prompts) == 1


def test_scrape_skips_linkedin_cleanly_if_nobody_signs_in():
    page = FakePage("about:blank", OTHER)
    ctx = FakeCtx(page, user_signs_in=False)
    assert run(linkedin.scrape(page, ctx, ["Java Developer"], 5)) == 0
    assert SIGNED_OUT_SEARCH not in page.visited                     # no search on a signed-out page
    events = [e for e, _ in ctx.events]
    assert "action_cleared" in events and "error" in events      # banner cleared, reason shown


def test_scrape_returns_when_stopped_during_sign_in():
    page = FakePage("about:blank", OTHER)
    ctx = FakeCtx(page)

    async def stopped_wait(*args):
        raise StopRequested("stopped")

    ctx.wait_for_user = stopped_wait
    assert run(linkedin.scrape(page, ctx, ["Java Developer"], 5)) == 0
