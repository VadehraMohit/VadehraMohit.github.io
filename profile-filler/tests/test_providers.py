"""Tests for all 4 AI provider adapters in both direct-fetch and native web-search modes."""

from __future__ import annotations

import json
from typing import Any, Dict

import httpx
import pytest

from app.providers import (
    GeminiProvider,
    GrokProvider,
    OpenAIProvider,
    OpenRouterProvider,
    ProviderError,
    create_provider,
)
from app.providers.base import parse_extracted_profile

SAMPLE_JSON_OUTPUT = json.dumps(
    {
        "name": "Ada Lovelace",
        "title": "Chief Mathematician",
        "company": "Analytical Engine Labs",
        "location": "London, UK",
        "source_url": "https://analytical-engine.example/team/ada",
        "confidence": "HIGH",
        "notes": "Found title, company, and location in bio header.",
    }
)

SAMPLE_JSON_NO_SOURCE = json.dumps(
    {
        "name": "Jane Example",
        "title": "VP Solar Projects",
        "company": "SunGrid Power",
        "location": "Austin, TX",
        "source_url": None,
        "confidence": "high",
        "notes": "Verified on company leadership page.",
    }
)


def test_parse_extracted_profile_fenced_and_null_normalization() -> None:
    raw = """Here is the result:
```json
{
  "name": "Alan Turing",
  "title": "Research Fellow",
  "company": "N/A",
  "location": "  ",
  "source_url": "null",
  "confidence": "Medium",
  "notes": "Company not listed."
}
```
"""
    profile = parse_extracted_profile(raw, fallback_source_url="https://example.org/alan")
    assert profile.name == "Alan Turing"
    assert profile.title == "Research Fellow"
    assert profile.company is None
    assert profile.location is None
    assert profile.source_url == "https://example.org/alan"
    assert profile.confidence == "medium"
    assert profile.notes == "Company not listed."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_id", "expected_cls", "expected_host", "model"),
    [
        ("openai", OpenAIProvider, "api.openai.com", "gpt-4o-mini"),
        ("grok", GrokProvider, "api.x.ai", "grok-3-mini"),
        ("openrouter", OpenRouterProvider, "openrouter.ai", "openai/gpt-4o-mini"),
    ],
)
async def test_openai_compatible_providers_direct_extract(
    provider_id: str,
    expected_cls: type,
    expected_host: str,
    model: str,
) -> None:
    captured: Dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["host"] = request.url.host
        captured["auth"] = request.headers.get("authorization")
        captured["referer"] = request.headers.get("http-referer")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": SAMPLE_JSON_OUTPUT}}]},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = create_provider(
        provider_id,
        api_key="test-secret-key-123",
        model=model,
        http_client=client,
    )
    assert isinstance(provider, expected_cls)

    try:
        profile = await provider.extract_profile(
            input_name="Ada Lovelace",
            url="https://example.org/ada",
            page_text="Ada Lovelace is Chief Mathematician at Analytical Engine Labs in London, UK.",
            context_hints={"Prior Employer": "Royal Society"},
        )
        assert captured["host"] == expected_host
        assert captured["auth"] == "Bearer test-secret-key-123"
        assert captured["body"]["model"] == model
        assert "Royal Society" in captured["body"]["messages"][1]["content"]
        if provider_id == "openrouter":
            assert captured["referer"] == "http://127.0.0.1:8000"

        assert profile.name == "Ada Lovelace"
        assert profile.title == "Chief Mathematician"
        assert profile.company == "Analytical Engine Labs"
        assert profile.location == "London, UK"
        assert profile.source_url == "https://analytical-engine.example/team/ada"
        assert profile.confidence == "high"
    finally:
        await provider.aclose()
        assert provider._api_key == ""
        await client.aclose()


@pytest.mark.asyncio
async def test_openai_web_search_responses_api_with_citation_backfill() -> None:
    captured: Dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": SAMPLE_JSON_NO_SOURCE,
                                "annotations": [
                                    {
                                        "type": "url_citation",
                                        "url": "https://sungrid.example/leadership/jane",
                                    }
                                ],
                            }
                        ],
                    }
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = create_provider(
        "openai", api_key="sk-test-search", model="gpt-4o-mini", http_client=client
    )
    try:
        profile = await provider.search_and_extract_profile(
            input_name="Jane Example",
            url="https://www.linkedin.com/in/jane-example",
            context_hints={"JobAdder employer": "SunGrid Power"},
            slug_hint="LinkedIn public slug: jane-example",
        )
        assert captured["path"] == "/v1/responses"
        assert captured["body"]["tools"] == [{"type": "web_search_preview"}]
        assert "SunGrid Power" in captured["body"]["input"]
        assert "jane-example" in captured["body"]["input"]
        assert profile.title == "VP Solar Projects"
        assert profile.source_url == "https://sungrid.example/leadership/jane"
    finally:
        await provider.aclose()
        await client.aclose()


@pytest.mark.asyncio
async def test_gemini_direct_and_google_search_grounding() -> None:
    calls: list[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(
            {
                "url": str(request.url),
                "header_key": request.headers.get("x-goog-api-key"),
                "body": body,
            }
        )
        if "tools" in body:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {"parts": [{"text": SAMPLE_JSON_NO_SOURCE}]},
                            "groundingMetadata": {
                                "groundingChunks": [
                                    {"web": {"uri": "https://sungrid.example/about"}}
                                ]
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": SAMPLE_JSON_OUTPUT}]}}]},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = create_provider(
        "gemini",
        api_key="AIza-secret-gemini-key",
        model="gemini-2.5-flash",
        http_client=client,
    )
    assert isinstance(provider, GeminiProvider)

    try:
        direct = await provider.extract_profile(
            input_name="Ada Lovelace",
            url="https://example.org/ada",
            page_text="Ada Lovelace — Chief Mathematician at Analytical Engine Labs.",
        )
        assert direct.name == "Ada Lovelace"
        assert "AIza-secret-gemini-key" not in calls[0]["url"]
        assert calls[0]["header_key"] == "AIza-secret-gemini-key"

        searched = await provider.search_and_extract_profile(
            input_name="Jane Example",
            url="https://www.linkedin.com/in/jane-example",
            context_hints={"Renewables evidence": "Utility solar"},
        )
        assert calls[1]["body"]["tools"] == [{"google_search": {}}]
        assert "Utility solar" in calls[1]["body"]["contents"][0]["parts"][0]["text"]
        assert searched.company == "SunGrid Power"
        assert searched.source_url == "https://sungrid.example/about"
    finally:
        await provider.aclose()
        assert provider._api_key == ""
        await client.aclose()


@pytest.mark.asyncio
async def test_grok_web_search_with_live_search_parameters() -> None:
    captured: Dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["host"] = request.url.host
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": SAMPLE_JSON_NO_SOURCE}}],
                "citations": ["https://news.example/jane-solar-appointment"],
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = create_provider("grok", api_key="xai-secret", model="grok-3-mini", http_client=client)
    try:
        profile = await provider.search_and_extract_profile(
            input_name="Jane Example",
            context_hints={"JobAdder location": "Austin, TX"},
        )
        assert captured["host"] == "api.x.ai"
        assert captured["body"]["search_parameters"]["mode"] == "on"
        assert profile.source_url == "https://news.example/jane-solar-appointment"
    finally:
        await provider.aclose()
        await client.aclose()


@pytest.mark.asyncio
async def test_openrouter_web_search_plugin() -> None:
    captured: Dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["host"] = request.url.host
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": SAMPLE_JSON_NO_SOURCE,
                            "annotations": [
                                {
                                    "type": "url_citation",
                                    "url_citation": {
                                        "url": "https://conference.example/speakers/jane"
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = create_provider(
        "openrouter",
        api_key="sk-or-secret",
        model="openai/gpt-4o-mini",
        http_client=client,
    )
    try:
        profile = await provider.search_and_extract_profile(
            input_name="Jane Example",
            context_hints={"JobAdder employer": "SunGrid Power"},
        )
        assert captured["host"] == "openrouter.ai"
        assert captured["body"]["plugins"] == [{"id": "web"}]
        assert profile.source_url == "https://conference.example/speakers/jane"
    finally:
        await provider.aclose()
        await client.aclose()


@pytest.mark.asyncio
async def test_provider_errors_redact_api_key() -> None:
    secret = "sk-ultra-secret-token-999"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": f"Invalid key provided: {secret}"}},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = create_provider("openai", api_key=secret, model="gpt-4o-mini", http_client=client)
    try:
        with pytest.raises(ProviderError) as exc_info:
            await provider.extract_profile(
                input_name="Test",
                url="https://example.org",
                page_text="Sample text",
            )
        err_msg = str(exc_info.value)
        assert secret not in err_msg
        assert "[REDACTED]" in err_msg
    finally:
        await provider.aclose()
        await client.aclose()


def test_create_provider_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError):
        create_provider("unknown-ai", api_key="abc", model="m1")
