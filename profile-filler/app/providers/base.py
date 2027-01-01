"""Abstract AI provider interface and shared structured-extraction & web-search helpers."""

from __future__ import annotations

import abc
import json
import re
from typing import Any, Dict, List, Optional

import httpx

from app.models import ExtractedProfile

SYSTEM_PROMPT = (
    "You are a precise data-extraction assistant. Given cleaned public webpage text "
    "and optional spreadsheet context hints, extract the person's profile details.\n"
    "Rules:\n"
    "1. Return ONLY a single valid JSON object with keys: "
    '"name", "title", "company", "location", "source_url", "confidence", "notes".\n'
    "2. Never fabricate or guess facts not supported by the provided text. "
    "Use null for any field not clearly present.\n"
    '3. "source_url" should be the source URL provided.\n'
    '4. "confidence" must be one of "high", "medium", or "low".\n'
    '5. "notes" must be a brief (<= 160 chars) factual note on what was found or missing.\n'
    "6. Do not include markdown fences or commentary outside the JSON object."
)

WEB_SEARCH_SYSTEM_PROMPT = (
    "You are a careful public-web research and profile-verification assistant. "
    "Use your built-in web search tool to find the person's CURRENT professional title, "
    "current employer/company, and current geographic location from publicly accessible web sources "
    "(company team/leadership pages, press releases, conference speaker bios, public registries, "
    "news articles, Wikipedia, GitHub, or indexed public snippets).\n"
    "Rules:\n"
    "1. Use the spreadsheet context hints (such as prior employer, prior title, location, or "
    "industry evidence) and any profile slug ONLY to disambiguate the right individual — do NOT "
    "blindly copy outdated prior values if public web sources show a newer role, employer, or location.\n"
    "2. If public web sources do not clearly confirm a field for this specific person, return null "
    "for that field rather than guessing.\n"
    "3. Return ONLY a single valid JSON object with keys: "
    '"name", "title", "company", "location", "source_url", "confidence", "notes".\n'
    '4. "source_url" must be the primary public URL that verifies the current information (or null if none).\n'
    '5. "confidence" must be "high" (clear match on current role/employer), "medium" (partial or slightly dated), '
    'or "low" (ambiguous or unverified).\n'
    '6. "notes" must be a brief (<= 180 chars) factual summary citing what was verified or whether role/employer changed.'
)


class ProviderError(RuntimeError):
    """Raised when an AI provider call fails. Always sanitized of secrets."""


def sanitize_secret(text: str, api_key: str) -> str:
    """Remove any accidental occurrence of an API key from error text."""
    if not api_key:
        return text
    return text.replace(api_key, "[REDACTED]")


def _format_context_hints(context_hints: Optional[Dict[str, str]]) -> str:
    if not context_hints:
        return ""
    lines = [f"- {k}: {v}" for k, v in context_hints.items() if v and str(v).strip()]
    if not lines:
        return ""
    return "Spreadsheet Context Hints (prior/baseline record for disambiguation):\n" + "\n".join(lines) + "\n"


def build_user_prompt(
    input_name: str,
    url: str,
    page_text: str,
    context_hints: Optional[Dict[str, str]] = None,
) -> str:
    name_line = input_name.strip() if input_name and input_name.strip() else "(not provided)"
    hints_block = _format_context_hints(context_hints)
    return (
        f"Spreadsheet Name Hint: {name_line}\n"
        f"Source URL: {url}\n"
        f"{hints_block}\n"
        f"Cleaned Public Webpage Content:\n{page_text}\n\n"
        "Extract JSON with keys: name, title, company, location, source_url, confidence, notes."
    )


def build_web_search_prompt(
    input_name: str,
    url: str,
    context_hints: Optional[Dict[str, str]] = None,
    slug_hint: str = "",
) -> str:
    name_line = input_name.strip() if input_name and input_name.strip() else "(not provided)"
    hints_block = _format_context_hints(context_hints)
    slug_line = f"URL Disambiguation Hint: {slug_hint}\n" if slug_hint else ""
    ref_url_line = f"Spreadsheet Reference URL: {url}\n" if url else ""
    return (
        f"Candidate / Person Name: {name_line}\n"
        f"{ref_url_line}"
        f"{slug_line}"
        f"{hints_block}\n"
        "Search public web sources to verify this person's CURRENT job title, CURRENT employer/company, "
        "and CURRENT location.\n"
        "Return ONLY valid JSON with keys: name, title, company, location, source_url, confidence, notes."
    )


def parse_extracted_profile(
    raw_text: str, fallback_source_url: Optional[str] = None
) -> ExtractedProfile:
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

    profile = ExtractedProfile.model_validate(data)
    if not profile.source_url and fallback_source_url:
        profile.source_url = fallback_source_url
    return profile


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
        context_hints: Optional[Dict[str, str]] = None,
    ) -> ExtractedProfile:
        """Extract structured profile fields from cleaned public page text."""

    @abc.abstractmethod
    async def search_and_extract_profile(
        self,
        *,
        input_name: str,
        url: str = "",
        context_hints: Optional[Dict[str, str]] = None,
        slug_hint: str = "",
    ) -> ExtractedProfile:
        """Search public web sources via the provider's built-in search tool and extract fields."""

    async def _post_openai_compatible(
        self,
        endpoint: str,
        *,
        input_name: str,
        url: str,
        page_text: str,
        context_hints: Optional[Dict[str, str]] = None,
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
                    "content": build_user_prompt(
                        input_name, url, page_text, context_hints=context_hints
                    ),
                },
            ],
        }
        if use_json_response_format:
            payload["response_format"] = {"type": "json_object"}

        data = await self._post_json(endpoint, headers=headers, payload=payload)

        try:
            content = data["choices"][0]["message"]["content"]
        except Exception as exc:
            raise ProviderError(
                f"{self.provider_id} returned an unexpected response structure"
            ) from exc

        if not isinstance(content, str) or not content.strip():
            raise ProviderError(f"{self.provider_id} returned empty message content")

        return parse_extracted_profile(content, fallback_source_url=url or None)

    async def _post_json(
        self,
        endpoint: str,
        *,
        headers: Dict[str, str],
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        try:
            response = await self._client.post(endpoint, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                f"{self.provider_id} request timed out after {self.timeout_sec:.0f}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                sanitize_secret(
                    f"{self.provider_id} network error: {type(exc).__name__}",
                    self._api_key,
                )
            ) from exc

        if response.status_code >= 400:
            raise ProviderError(
                f"{self.provider_id} API error ({extract_error_detail(response, self._api_key)})"
            )

        try:
            data = response.json()
        except Exception as exc:
            raise ProviderError(
                f"{self.provider_id} returned a non-JSON API response"
            ) from exc

        if not isinstance(data, dict):
            raise ProviderError(f"{self.provider_id} returned an unexpected payload type")
        return data


def first_citation_url(citations: List[Any]) -> Optional[str]:
    """Return the first valid http(s) URL from a list of string or dict citations."""
    for item in citations:
        if isinstance(item, str) and item.startswith(("http://", "https://")):
            return item
        if isinstance(item, dict):
            for key in ("url", "uri", "source_url"):
                val = item.get(key)
                if isinstance(val, str) and val.startswith(("http://", "https://")):
                    return val
            nested = item.get("url_citation") or item.get("web")
            if isinstance(nested, dict):
                for key in ("url", "uri"):
                    val = nested.get(key)
                    if isinstance(val, str) and val.startswith(("http://", "https://")):
                        return val
    return None
