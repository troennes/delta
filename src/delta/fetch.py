"""Fetching pages, either with plain HTTP or a headless browser."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

from .config import Target

log = logging.getLogger(__name__)


class FetchError(Exception):
    pass


@dataclass
class FetchResult:
    html: str | bytes
    final_url: str
    status: int
    elapsed: float
    method: str  # "http" or "browser"

    @property
    def size(self) -> int:
        return len(self.html)


def fetch(target: Target, user_agent: str) -> FetchResult:
    if target.render:
        return _fetch_browser(target, user_agent)
    return _fetch_http(target, user_agent)


def _fetch_http(target: Target, user_agent: str) -> FetchResult:
    headers = {
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        **target.headers,
    }
    log.debug("GET %s (timeout %.0fs)", target.url, target.timeout)
    start = time.monotonic()
    try:
        with httpx.Client(follow_redirects=True, timeout=target.timeout, headers=headers) as client:
            resp = client.get(target.url)
    except httpx.TimeoutException:
        raise FetchError(f"timed out after {target.timeout:.0f}s fetching {target.url}") from None
    except httpx.HTTPError as e:
        raise FetchError(f"request to {target.url} failed: {type(e).__name__}: {e}") from None
    elapsed = time.monotonic() - start
    if resp.history:
        log.debug("redirected: %s", " -> ".join(str(r.url) for r in [*resp.history, resp]))
    log.debug(
        "HTTP %s, %d bytes, content-type %r, %.2fs",
        resp.status_code, len(resp.content), resp.headers.get("content-type"), elapsed,
    )
    if resp.status_code >= 400:
        hint = ""
        if resp.status_code in (401, 403, 429):
            hint = " (the site may be blocking automated requests; try 'render: true' or custom headers)"
        raise FetchError(f"HTTP {resp.status_code} {resp.reason_phrase} from {resp.url}{hint}")
    # If the server declared a charset, trust httpx's decoding; otherwise give
    # BeautifulSoup the bytes so it can honour <meta charset>.
    content_type = resp.headers.get("content-type", "")
    html: str | bytes = resp.text if "charset=" in content_type.lower() else resp.content
    return FetchResult(html=html, final_url=str(resp.url), status=resp.status_code, elapsed=elapsed, method="http")


def _fetch_browser(target: Target, user_agent: str) -> FetchResult:
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise FetchError(
            "target has 'render: true' but Playwright is not installed; run "
            "'uv sync --extra render && uv run playwright install --with-deps chromium'"
        ) from None

    timeout_ms = target.timeout * 1000
    log.debug("browser GET %s (timeout %.0fs)", target.url, target.timeout)
    start = time.monotonic()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(
                    user_agent=user_agent,
                    locale="en-US",
                    extra_http_headers=target.headers or None,
                )
                page = context.new_page()
                resp = page.goto(target.url, wait_until="load", timeout=timeout_ms)
                status = resp.status if resp else 0
                log.debug("browser: HTTP %s, load event after %.2fs", status, time.monotonic() - start)
                if status >= 400:
                    raise FetchError(f"HTTP {status} from {page.url}")
                try:
                    page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 10_000))
                except PlaywrightTimeout:
                    log.debug("browser: network did not go idle within 10s, continuing")
                if target.selector:
                    try:
                        page.wait_for_selector(target.selector, state="attached", timeout=timeout_ms)
                    except PlaywrightTimeout:
                        log.debug("browser: selector %r did not appear in time", target.selector)
                if target.wait:
                    page.wait_for_timeout(target.wait * 1000)
                html = page.content()
                final_url = page.url
            finally:
                browser.close()
    except FetchError:
        raise
    except PlaywrightTimeout:
        raise FetchError(f"browser timed out after {target.timeout:.0f}s loading {target.url}") from None
    except PlaywrightError as e:
        msg = str(e).splitlines()[0] if str(e) else type(e).__name__
        raise FetchError(f"browser failed loading {target.url}: {msg}") from None
    elapsed = time.monotonic() - start
    log.debug("browser: %d chars of HTML after %.2fs", len(html), elapsed)
    return FetchResult(html=html, final_url=final_url, status=status, elapsed=elapsed, method="browser")
