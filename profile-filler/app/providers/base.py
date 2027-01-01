"""Abstract AI provider interface and shared structured-extraction helpers."""

from __future__ import annotations

import abc
import json
import re
from typing import Any, Dict, Optional

import httpx

from app.models import ExtractedProfile

SYSTEM_PROMPT = (
    "You are a precise data-extraction assistant. Given cleaned public webpage text "
    "and an optional hint name from a spreadsheet, extract the person's profile details.\n"
    "Rules:\n"
    "1. Return ONLY a single valid JSON object with keys: "
    '"name", "title", "company", "location", "confidence", "notes".\n'
    "2. Never fabricate or guess facts not supported by the provided text. "
    "Use null for any field not clearly present.\n"
    '3. "confidence" must be one of "high", "medium", or "low".\n'
    '4. "notes" must be a brief (<= 140 chars) factual note on what was found or missing.\n'
    "5. Do not include markdown fences or commentary outside the JSON object."
)


class ProviderError(RuntimeError):
    """Raised when an AI provider call fails. Always sanitized of secrets."""


def sanitize_secret(text: str, api_key: str) -> str:
    """Remove any accidental occurrence of an API key from error text."""
    if not api_key:
        return text
    return text.replace(api_key, "[REDACTED]")


def build_user_prompt(input_name: str, url: str, page_text: str) -> str:
    name_line = input_name.strip() if input_name and input_name.strip() else "(not provided)"
    return (
        f"Spreadsheet Name Hint: {name_line}\n"
        f"Source URL: {url}\n\n"
        f"Cleaned Public Webpage Content:\n{page_text}\n\n"
        "Extract JSON with keys: name, title, company, location, confidence, notes."
    )


def parse_extracted_profile(raw_text: str) -> ExtractedProfile:
    """Parse JSON (tolerating optional markdown fences) and validate with Pydantic."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    else:
        first_brace = cleaned.find("{")
        last_brace = cleaned.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            cleaned = cleaned[first_brace : last_brace + 1]

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"Model returned invalid JSON: {exc.msg}") from exc

    if not isinstance(data, dict):
        raise ProviderError("Model response JSON must be an object.")

    return ExtractedProfile.model_validate(data)


def extract_error_detail(response: httpx.Response, api_key: str) -> str:
    """Extract a concise, secret-safe error message from a provider HTTP error response."""
    detail = f"HTTP {response.status_code}"
    try:
        payload = response.json()
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict) and err.get("message"):
                detail = f"HTTP {response.status_code}: {err['message']}"
            elif isinstance(err, str):
                detail = f"HTTP {response.status_code}: {err}"
            elif payload.get("message"):
                detail = f"HTTP {response.status_code}: {payload['message']}"
    except Exception:
        body = (response.text or "").strip()[:200]
        if body:
            detail = f"HTTP {response.status_code}: {body}"
    return sanitize_secret(detail, api_key)


class AIProvider(abc.ABC):
    """AI-agnostic interface implemented by every model provider adapter."""

    provider_id: str = "base"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_sec: float = 30.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("API key is required.")
        self._api_key = api_key.strip()
        self.model = model.strip()
        self.timeout_sec = timeout_sec
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_sec, connect=10.0)
        )

    async def aclose(self) -> None:
        """Close the HTTP client and wipe the in-memory API key reference."""
        self._api_key = ""
        if self._owns_client:
            await self._client.aclose()

    @abc.abstractmethod
    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
    ) -> ExtractedProfile:
        """Extract structured profile fields from cleaned public page text."""

    async def _post_openai_compatible(
        self,
        endpoint: str,
        *,
        input_name: str,
        url: str,
        page_text: str,
        extra_headers: Optional[Dict[str, str]] = None,
        use_json_response_format: bool = True,
    ) -> ExtractedProfile:
        headers: Dict[str, str] = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)

        payload: Dict[str, Any] = {
            "model": self.model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": build_user_prompt(input_name, url, page_text),
                },
            ],
        }
        if use_json_response_format:
            payload["response_format"] = {"type": "json_object"}

        try:
            response = await self._client.post(endpoint, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                f"{self.provider_id} request timed out after {self.timeout_sec:.0f}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                sanitize_secret(f"{self.provider_id} network error: {type(exc).__name__}", self._api_key)
            ) from exc

        if response.status_code >= 400:
            raise ProviderError(
                f"{self.provider_id} API error ({extract_error_detail(response, self._api_key)})"
            )

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except Exception as exc:
            raise ProviderError(
                f"{self.provider_id} returned an unexpected response structure"
            ) from exc

        if not isinstance(content, str) or not content.strip():
            raise ProviderError(f"{self.provider_id} returned empty message content")

        return parse_extracted_profile(content)
