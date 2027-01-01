"""Tests for all 4 AI provider adapters (OpenAI, Grok, Gemini, OpenRouter)."""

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
        "confidence": "HIGH",
        "notes": "Found title, company, and location in bio header.",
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
  "confidence": "Medium",
  "notes": "Company not listed."
}
```
"""
    profile = parse_extracted_profile(raw)
    assert profile.name == "Alan Turing"
    assert profile.title == "Research Fellow"
    assert profile.company is None
    assert profile.location is None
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
async def test_openai_compatible_providers(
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
        )
        assert captured["host"] == expected_host
        assert captured["auth"] == "Bearer test-secret-key-123"
        assert captured["body"]["model"] == model
        if provider_id == "openrouter":
            assert captured["referer"] == "http://127.0.0.1:8000"

        assert profile.name == "Ada Lovelace"
        assert profile.title == "Chief Mathematician"
        assert profile.company == "Analytical Engine Labs"
        assert profile.location == "London, UK"
        assert profile.confidence == "high"
    finally:
        await provider.aclose()
        assert provider._api_key == ""
        await client.aclose()


@pytest.mark.asyncio
async def test_gemini_provider_uses_header_key_and_parses_response() -> None:
    captured: Dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["header_key"] = request.headers.get("x-goog-api-key")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": SAMPLE_JSON_OUTPUT}],
                        }
                    }
                ]
            },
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
        profile = await provider.extract_profile(
            input_name="Ada Lovelace",
            url="https://example.org/ada",
            page_text="Ada Lovelace — Chief Mathematician at Analytical Engine Labs.",
        )
        # Key must be sent in header, never in URL query string.
        assert "AIza-secret-gemini-key" not in captured["url"]
        assert captured["header_key"] == "AIza-secret-gemini-key"
        assert captured["body"]["generationConfig"]["responseMimeType"] == "application/json"
        assert profile.name == "Ada Lovelace"
        assert profile.company == "Analytical Engine Labs"
    finally:
        await provider.aclose()
        assert provider._api_key == ""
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
