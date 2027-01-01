"""Tests for polite public-page fetching, robots.txt, backoff, pacing, wall & LinkedIn detection."""

from __future__ import annotations

import time
from typing import Dict, List

import httpx
import pytest

from app.fetcher import (
    PoliteFetcher,
    detect_block_or_wall,
    extract_clean_page_text,
    extract_url_slug_hint,
    is_likely_login_walled_url,
    normalize_url,
)
from app.models import FetchOutcome


def test_normalize_url() -> None:
    assert normalize_url("https://example.com/bio") == "https://example.com/bio"
    assert normalize_url("example.com/bio") == "https://example.com/bio"
    assert normalize_url("") is None
    assert normalize_url("not a url") is None
    assert normalize_url("ftp://example.com/file") is None


def test_login_walled_url_and_slug_hint_helpers() -> None:
    walled_in, reason_in = is_likely_login_walled_url(
        "https://www.linkedin.com/in/jane-doe-12345"
    )
    assert walled_in is True
    assert "linkedin" in reason_in.lower()
    assert "jane-doe-12345" in extract_url_slug_hint(
        "https://www.linkedin.com/in/jane-doe-12345"
    )

    walled_rec, reason_rec = is_likely_login_walled_url(
        "https://www.linkedin.com/recruiter/profile/16053064346,PTS,PTS"
    )
    assert walled_rec is True
    assert "recruiter" in reason_rec.lower()
    assert "recruiter" in extract_url_slug_hint(
        "https://www.linkedin.com/recruiter/profile/16053064346,PTS,PTS"
    ).lower()

    walled_pub, _ = is_likely_login_walled_url("https://en.wikipedia.org/wiki/Ada_Lovelace")
    assert walled_pub is False


def test_extract_clean_page_text_strips_scripts_and_keeps_metadata() -> None:
    html = """
    <html>
      <head>
        <title>Jane Doe — Principal Engineer</title>
        <meta property="og:description" content="Principal Engineer at Acme Corp in Sydney, Australia." />
        <script type="application/ld+json">{"@type":"Person","name":"Jane Doe","jobTitle":"Principal Engineer"}</script>
        <script>console.log("should not appear");</script>
        <style>.hidden { display: none; }</style>
      </head>
      <body>
        <h1>Jane Doe</h1>
        <p>Principal Engineer at Acme Corp, based in Sydney.</p>
      </body>
    </html>
    """
    title, text = extract_clean_page_text(html)
    assert title == "Jane Doe — Principal Engineer"
    assert "Principal Engineer at Acme Corp" in text
    assert "JSON-LD" in text
    assert "should not appear" not in text
    assert ".hidden" not in text


def test_detect_block_or_wall_patterns() -> None:
    assert detect_block_or_wall("https://site.com/p", 403, "Forbidden") is not None
    assert detect_block_or_wall("https://linkedin.com/in/x", 999, "") is not None
    assert detect_block_or_wall("https://site.com/authwall?trk=1", 200, "<html></html>") is not None
    assert (
        detect_block_or_wall(
            "https://site.com/p",
            200,
            "<html><title>Just a moment...</title><div class='cf-challenge'>Verify you are human</div></html>",
            "Just a moment...",
        )
        is not None
    )
    assert (
        detect_block_or_wall(
            "https://example.org/jane",
            200,
            "<html><title>Jane Doe</title><body><p>Bio text here.</p></body></html>",
            "Jane Doe",
        )
        is None
    )


@pytest.mark.asyncio
async def test_fetcher_respects_robots_txt() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<html><title>Public</title><body>Hello world public bio page.</body></html>",
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    fetcher = PoliteFetcher(
        delay_min_sec=0.0,
        delay_max_sec=0.0,
        respect_robots_txt=True,
        http_client=client,
    )
    try:
        blocked = await fetcher.fetch("https://example.org/private/profile")
        assert blocked.outcome == FetchOutcome.SKIPPED
        assert "robots.txt" in blocked.reason.lower()

        allowed = await fetcher.fetch("https://example.org/public/profile")
        assert allowed.outcome == FetchOutcome.OK
        assert "Hello world" in allowed.extracted_text
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_fetcher_backs_off_on_429_and_succeeds() -> None:
    attempts: Dict[str, int] = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<html><title>Recovered</title><body>Profile details for Mohit Vadehra.</body></html>",
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    fetcher = PoliteFetcher(
        delay_min_sec=0.0,
        delay_max_sec=0.0,
        max_retries=2,
        http_client=client,
    )
    try:
        res = await fetcher.fetch("https://example.org/profile")
        assert attempts["count"] == 2
        assert res.outcome == FetchOutcome.OK
        assert "Mohit Vadehra" in res.extracted_text
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_fetcher_marks_exhausted_503_and_403_as_blocked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/busy":
            return httpx.Response(503, headers={"Retry-After": "0"})
        return httpx.Response(403, text="Forbidden")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    fetcher = PoliteFetcher(
        delay_min_sec=0.0,
        delay_max_sec=0.0,
        max_retries=1,
        http_client=client,
    )
    try:
        res_busy = await fetcher.fetch("https://example.org/busy")
        assert res_busy.outcome == FetchOutcome.BLOCKED
        assert res_busy.status_code == 503

        res_403 = await fetcher.fetch("https://example.org/secret")
        assert res_403.outcome == FetchOutcome.BLOCKED
        assert res_403.status_code == 403
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_fetcher_per_domain_pacing() -> None:
    timestamps: List[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        timestamps.append(time.monotonic())
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<html><body>Public content for pacing test.</body></html>",
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    fetcher = PoliteFetcher(
        delay_min_sec=0.08,
        delay_max_sec=0.08,
        respect_robots_txt=False,
        http_client=client,
    )
    try:
        await fetcher.fetch("https://paced.example/a")
        await fetcher.fetch("https://paced.example/b")
        assert len(timestamps) == 2
        assert (timestamps[1] - timestamps[0]) >= 0.06
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_fetcher_playwright_fallback_on_sparse_spa(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<html><head><title>App</title></head><body><div id='root'></div></body></html>",
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    fetcher = PoliteFetcher(
        delay_min_sec=0.0,
        delay_max_sec=0.0,
        respect_robots_txt=False,
        use_playwright_fallback=True,
        http_client=client,
    )

    async def fake_playwright(url: str):
        return (
            200,
            url,
            "<html><head><title>Rendered Profile</title></head>"
            "<body><h1>Grace Hopper</h1><p>Rear Admiral at US Navy, Arlington VA. "
            "Pioneer of computer programming and compiler design.</p></body></html>",
        )

    monkeypatch.setattr(fetcher, "_fetch_via_playwright", fake_playwright)
    try:
        res = await fetcher.fetch("https://spa.example/grace")
        assert res.outcome == FetchOutcome.OK
        assert res.fetch_method == "playwright"
        assert "Grace Hopper" in res.extracted_text
    finally:
        await client.aclose()
