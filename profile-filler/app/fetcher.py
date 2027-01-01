"""Polite, rate-limited public web page fetcher with robots.txt and block detection.

Design principles:
- Respectful public-page fetching only (transparent User-Agent, per-domain pacing,
  randomized human-paced jitter, exponential backoff on 429/503, robots.txt support).
- Clean detection and reporting of login walls, CAPTCHAs, WAF challenges, and 403/999 blocks.
- Deliberately does NOT include CAPTCHA bypass, anti-bot evasion, or credential-wall bypass.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from app.config import (
    DEFAULT_USER_AGENT,
    MAX_EXTRACTED_TEXT_CHARS,
    MAX_PAGE_BYTES,
)
from app.models import FetchOutcome, FetchResult

_BLOCKED_HTTP_STATUSES = {
    401: "Authentication required (HTTP 401)",
    403: "Access forbidden (HTTP 403) — site restricts automated requests or requires sign-in",
    407: "Proxy authentication required (HTTP 407)",
    451: "Unavailable for legal reasons (HTTP 451)",
    999: "Request denied by site policy (HTTP 999 — common on LinkedIn auth-gated profiles)",
}

_AUTH_URL_PATTERNS = (
    "/login",
    "/signin",
    "/sign-in",
    "/authwall",
    "/uas/login",
    "/accounts/login",
    "/checkpoint/challenge",
    "/session/new",
)

_CAPTCHA_OR_CHALLENGE_SIGNATURES = (
    "g-recaptcha",
    "h-captcha",
    "hcaptcha",
    "cf-challenge",
    "challenge-platform",
    "attention required! | cloudflare",
    "just a moment...",
    "verify you are human",
    "please verify you are a human",
    "are you a robot",
    "captcha-delivery",
    "datadome",
    "px-captcha",
    "bot verification",
)

_AUTH_WALL_SIGNATURES = (
    "join linkedin",
    "sign in to view",
    "log in to view",
    "sign in to continue",
    "please log in to continue",
    "you must log in to continue",
    "create an account to view",
)

_RETRYABLE_STATUSES = {429, 503}

_LOGIN_WALLED_HOSTS = (
    "linkedin.com",
    "facebook.com",
    "instagram.com",
)


def is_likely_login_walled_url(raw_url: str) -> Tuple[bool, str]:
    """Identify URLs known to require authentication (e.g. LinkedIn / Recruiter) before fetching."""
    normalized = normalize_url(raw_url)
    if not normalized:
        return False, ""
    parsed = urlparse(normalized)
    host = parsed.netloc.lower()
    path = parsed.path.lower()

    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        if "/recruiter/" in path or "/talent/" in path:
            return True, "LinkedIn Recruiter URL (private login-gated link)"
        return True, "LinkedIn URL (login-walled for unauthenticated requests)"

    for gated_host in _LOGIN_WALLED_HOSTS:
        if host == gated_host or host.endswith(f".{gated_host}"):
            return True, f"Login-gated platform ({host})"

    for pattern in _AUTH_URL_PATTERNS:
        if pattern in path:
            return True, f"Authentication URL path ({pattern})"

    return False, ""


def extract_url_slug_hint(raw_url: str) -> str:
    """Extract a clean, human-readable profile slug hint from a URL when helpful for disambiguation."""
    normalized = normalize_url(raw_url)
    if not normalized:
        return ""
    parsed = urlparse(normalized)
    host = parsed.netloc.lower()
    segments = [seg for seg in parsed.path.split("/") if seg]
    if not segments:
        return ""

    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        first = segments[0].lower()
        if first in {"in", "pub"} and len(segments) >= 2:
            slug = segments[1].strip()
            return f"LinkedIn public slug: {slug}"
        if first == "recruiter":
            return "LinkedIn Recruiter internal profile reference (not a public slug)"
        return ""

    return f"Reference URL: {normalized}"


def normalize_url(raw_url: str) -> Optional[str]:
    """Validate and normalize a URL string. Returns None if invalid or unsupported scheme."""
    if not raw_url:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", cleaned):
        if "." in cleaned and " " not in cleaned:
            cleaned = f"https://{cleaned}"
        else:
            return None
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    return cleaned


def detect_block_or_wall(
    final_url: str,
    status_code: int,
    html_text: str,
    page_title: str = "",
) -> Optional[str]:
    """Detect HTTP blocks, login redirects, CAPTCHAs, or auth walls without attempting bypass."""
    if status_code in _BLOCKED_HTTP_STATUSES:
        return _BLOCKED_HTTP_STATUSES[status_code]

    parsed_final = urlparse(final_url)
    path_lower = parsed_final.path.lower()
    for pattern in _AUTH_URL_PATTERNS:
        if pattern in path_lower:
            return f"Redirected to login/authentication wall ({parsed_final.netloc}{parsed_final.path})"

    sample_lower = (page_title + "\n" + html_text[:15000]).lower()
    for sig in _CAPTCHA_OR_CHALLENGE_SIGNATURES:
        if sig in sample_lower:
            return f"CAPTCHA or bot-verification challenge detected ('{sig}') — skipped respectfully"

    title_lower = page_title.lower()
    if any(tok in title_lower for tok in ("sign in", "log in", "login", "access denied", "just a moment")):
        return f"Page requires sign-in or access verification (title: '{page_title.strip()}')"

    # Only flag soft auth-wall copy when visible body is short (avoids false positives on normal pages with a header Sign In link).
    visible_len = len(re.sub(r"<[^>]+>", " ", html_text).strip())
    if visible_len < 1500:
        for sig in _AUTH_WALL_SIGNATURES:
            if sig in sample_lower:
                return f"Login or auth wall detected ('{sig}') — skipped respectfully"

    return None


def extract_clean_page_text(html: str, max_chars: int = MAX_EXTRACTED_TEXT_CHARS) -> Tuple[str, str]:
    """Extract page title, public metadata/JSON-LD, and readable visible text from HTML."""
    soup = BeautifulSoup(html, "html.parser")

    title = ""
    if soup.title and soup.title.string:
        title = re.sub(r"\s+", " ", soup.title.string).strip()

    parts: List[str] = []
    if title:
        parts.append(f"Page Title: {title}")

    # Collect public OpenGraph / standard meta description tags
    meta_fields: List[str] = []
    for attr_name, attr_val, label in (
        ("property", "og:title", "OG Title"),
        ("property", "og:description", "OG Description"),
        ("name", "description", "Meta Description"),
        ("name", "author", "Meta Author"),
    ):
        tag = soup.find("meta", attrs={attr_name: attr_val})
        if tag and tag.get("content"):
            content = re.sub(r"\s+", " ", str(tag["content"])).strip()
            if content:
                meta_fields.append(f"{label}: {content}")
    if meta_fields:
        parts.append("\n".join(meta_fields))

    # Collect public JSON-LD structured data (e.g., schema.org Person / Organization)
    jsonld_snippets: List[str] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw_json = (script.string or script.get_text() or "").strip()
        if not raw_json:
            continue
        try:
            parsed = json.loads(raw_json)
            compact = json.dumps(parsed, ensure_ascii=False)
            if len(compact) > 2000:
                compact = compact[:2000] + "..."
            jsonld_snippets.append(compact)
        except Exception:
            continue
    if jsonld_snippets:
        parts.append("Structured Data (JSON-LD):\n" + "\n".join(jsonld_snippets[:2]))

    # Remove non-visible elements before extracting body text
    for tag in soup(["script", "style", "noscript", "svg", "template", "iframe"]):
        tag.decompose()

    raw_text = soup.get_text(separator="\n")
    cleaned_lines: List[str] = []
    for line in raw_text.splitlines():
        compact_line = re.sub(r"\s+", " ", line).strip()
        if compact_line:
            cleaned_lines.append(compact_line)
    body_text = "\n".join(cleaned_lines)
    if body_text:
        parts.append("Visible Page Text:\n" + body_text)

    combined = "\n\n".join(parts)
    if len(combined) > max_chars:
        combined = combined[:max_chars] + "\n...[truncated]"
    return title, combined


class DomainPacer:
    """Enforces low per-domain concurrency (1 at a time) and randomized human-paced jitter."""

    def __init__(self, delay_min_sec: float = 2.0, delay_max_sec: float = 4.5) -> None:
        self.delay_min_sec = max(0.0, delay_min_sec)
        self.delay_max_sec = max(self.delay_min_sec, delay_max_sec)
        self._locks: Dict[str, asyncio.Lock] = {}
        self._last_request_at: Dict[str, float] = {}

    def _lock_for(self, domain: str) -> asyncio.Lock:
        lock = self._locks.get(domain)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[domain] = lock
        return lock

    async def wait_turn(self, domain: str) -> asyncio.Lock:
        """Acquire per-domain lock and wait for the randomized delay since last access."""
        lock = self._lock_for(domain)
        await lock.acquire()
        try:
            last_ts = self._last_request_at.get(domain)
            if last_ts is not None and self.delay_max_sec > 0:
                target_delay = random.uniform(self.delay_min_sec, self.delay_max_sec)
                elapsed = time.monotonic() - last_ts
                remaining = target_delay - elapsed
                if remaining > 0:
                    await asyncio.sleep(remaining)
            return lock
        except Exception:
            lock.release()
            raise

    def mark_finished(self, domain: str, lock: asyncio.Lock) -> None:
        self._last_request_at[domain] = time.monotonic()
        if lock.locked():
            lock.release()


class PoliteFetcher:
    """Fetches public web pages politely with pacing, backoff, robots.txt, and block detection."""

    def __init__(
        self,
        *,
        delay_min_sec: float = 2.0,
        delay_max_sec: float = 4.5,
        respect_robots_txt: bool = True,
        use_playwright_fallback: bool = False,
        max_retries: int = 3,
        request_timeout_sec: float = 15.0,
        user_agent: str = DEFAULT_USER_AGENT,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.respect_robots_txt = respect_robots_txt
        self.use_playwright_fallback = use_playwright_fallback
        self.max_retries = max_retries
        self.request_timeout_sec = request_timeout_sec
        self.user_agent = user_agent
        self._pacer = DomainPacer(delay_min_sec=delay_min_sec, delay_max_sec=delay_max_sec)
        self._robots_cache: Dict[str, Optional[RobotFileParser]] = {}
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(request_timeout_sec, connect=10.0),
            follow_redirects=True,
            max_redirects=5,
            headers={
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _is_allowed_by_robots(self, url: str) -> bool:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self._robots_cache:
            robots_url = f"{origin}/robots.txt"
            parser: Optional[RobotFileParser] = None
            try:
                resp = await self._client.get(robots_url, timeout=8.0)
                if resp.status_code == 200 and resp.text:
                    rp = RobotFileParser()
                    rp.set_url(robots_url)
                    rp.parse(resp.text.splitlines())
                    parser = rp
            except Exception:
                # RFC 9309: if robots.txt is unreachable, treat as no disallow rules.
                parser = None
            self._robots_cache[origin] = parser

        cached = self._robots_cache[origin]
        if cached is None:
            return True
        return cached.can_fetch(self.user_agent, url)

    def _compute_backoff(self, attempt: int, retry_after: Optional[str]) -> float:
        if retry_after:
            try:
                parsed = float(retry_after.strip())
                if parsed >= 0:
                    return min(parsed, 30.0)
            except ValueError:
                pass
        base = min(2.0 ** (attempt + 1), 20.0)
        return base + random.uniform(0.25, 1.0)

    async def _fetch_via_playwright(self, url: str) -> Optional[Tuple[int, str, str]]:
        """Render a public JS-heavy page cleanly in headless Chromium (no stealth/bypass)."""
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return None

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                context = await browser.new_context(user_agent=self.user_agent)
                page = await context.new_page()
                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=int(self.request_timeout_sec * 1000),
                )
                try:
                    await page.wait_for_load_state("networkidle", timeout=5000)
                except Exception:
                    pass
                html = await page.content()
                status = response.status if response else 200
                final_url = page.url or url
                return status, final_url, html
            finally:
                await browser.close()

    async def fetch(self, raw_url: str) -> FetchResult:
        """Fetch a single public URL politely and return cleaned text or a structured block/skip result."""
        url = normalize_url(raw_url)
        if not url:
            return FetchResult(
                outcome=FetchOutcome.SKIPPED,
                url=raw_url or "",
                reason="Missing or invalid URL",
            )

        parsed = urlparse(url)
        domain = parsed.netloc.lower()

        lock = await self._pacer.wait_turn(domain)
        try:
            if self.respect_robots_txt:
                allowed = await self._is_allowed_by_robots(url)
                if not allowed:
                    return FetchResult(
                        outcome=FetchOutcome.SKIPPED,
                        url=url,
                        reason="Disallowed by site's robots.txt policy",
                    )

            response: Optional[httpx.Response] = None
            last_exc: Optional[Exception] = None

            for attempt in range(self.max_retries + 1):
                try:
                    response = await self._client.get(url)
                except httpx.TimeoutException as exc:
                    last_exc = exc
                    if attempt < self.max_retries:
                        await asyncio.sleep(self._compute_backoff(attempt, None))
                        continue
                    return FetchResult(
                        outcome=FetchOutcome.ERROR,
                        url=url,
                        reason=f"Request timed out after {self.request_timeout_sec:.0f}s",
                    )
                except httpx.HTTPError as exc:
                    last_exc = exc
                    return FetchResult(
                        outcome=FetchOutcome.ERROR,
                        url=url,
                        reason=f"Network error: {type(exc).__name__}",
                    )

                if response.status_code in _RETRYABLE_STATUSES and attempt < self.max_retries:
                    delay = self._compute_backoff(attempt, response.headers.get("Retry-After"))
                    await asyncio.sleep(delay)
                    continue
                break

            if response is None:
                return FetchResult(
                    outcome=FetchOutcome.ERROR,
                    url=url,
                    reason=f"Failed to fetch page: {last_exc or 'unknown error'}",
                )

            final_url = str(response.url)
            status_code = response.status_code

            if status_code in _RETRYABLE_STATUSES:
                return FetchResult(
                    outcome=FetchOutcome.BLOCKED,
                    url=url,
                    final_url=final_url,
                    status_code=status_code,
                    reason=f"Rate-limited by site (HTTP {status_code}) after {self.max_retries} retries",
                )

            content_type = response.headers.get("content-type", "").lower()
            raw_bytes = response.content[:MAX_PAGE_BYTES]
            html_text = raw_bytes.decode(response.encoding or "utf-8", errors="replace")

            if status_code in _BLOCKED_HTTP_STATUSES:
                return FetchResult(
                    outcome=FetchOutcome.BLOCKED,
                    url=url,
                    final_url=final_url,
                    status_code=status_code,
                    reason=_BLOCKED_HTTP_STATUSES[status_code],
                )

            if status_code >= 400:
                return FetchResult(
                    outcome=FetchOutcome.ERROR,
                    url=url,
                    final_url=final_url,
                    status_code=status_code,
                    reason=f"HTTP error {status_code}",
                )

            if content_type and not any(
                allowed_ct in content_type for allowed_ct in ("text/html", "application/xhtml", "text/plain")
            ):
                return FetchResult(
                    outcome=FetchOutcome.SKIPPED,
                    url=url,
                    final_url=final_url,
                    status_code=status_code,
                    reason=f"Unsupported content type ({content_type.split(';')[0]})",
                )

            title, extracted_text = extract_clean_page_text(html_text)
            block_reason = detect_block_or_wall(final_url, status_code, html_text, title)
            if block_reason:
                return FetchResult(
                    outcome=FetchOutcome.BLOCKED,
                    url=url,
                    final_url=final_url,
                    status_code=status_code,
                    page_title=title,
                    fetch_method="httpx",
                    reason=block_reason,
                )

            # Optional Playwright fallback for legitimate public JS-rendered pages with sparse static HTML
            fetch_method = "httpx"
            fallback_note = ""
            if self.use_playwright_fallback and len(extracted_text.strip()) < 220:
                try:
                    pw_result = await self._fetch_via_playwright(url)
                    if pw_result is not None:
                        pw_status, pw_final_url, pw_html = pw_result
                        pw_title, pw_text = extract_clean_page_text(pw_html)
                        pw_block = detect_block_or_wall(pw_final_url, pw_status, pw_html, pw_title)
                        if pw_block:
                            return FetchResult(
                                outcome=FetchOutcome.BLOCKED,
                                url=url,
                                final_url=pw_final_url,
                                status_code=pw_status,
                                page_title=pw_title,
                                fetch_method="playwright",
                                reason=pw_block,
                            )
                        if len(pw_text.strip()) > len(extracted_text.strip()):
                            title = pw_title
                            extracted_text = pw_text
                            final_url = pw_final_url
                            status_code = pw_status
                            fetch_method = "playwright"
                    else:
                        fallback_note = "Playwright not installed; used static HTML"
                except Exception as exc:
                    fallback_note = f"Playwright fallback unavailable ({type(exc).__name__}); used static HTML"

            if not extracted_text.strip():
                return FetchResult(
                    outcome=FetchOutcome.SKIPPED,
                    url=url,
                    final_url=final_url,
                    status_code=status_code,
                    fetch_method=fetch_method,
                    reason="No readable text found on page",
                )

            return FetchResult(
                outcome=FetchOutcome.OK,
                url=url,
                final_url=final_url,
                status_code=status_code,
                page_title=title,
                extracted_text=extracted_text,
                fetch_method=fetch_method,
                reason=fallback_note,
            )
        finally:
            self._pacer.mark_finished(domain, lock)
