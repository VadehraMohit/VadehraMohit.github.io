"""Google Gemini Generative Language API provider adapter."""

from __future__ import annotations

from typing import Any, Dict

import httpx

from app.models import ExtractedProfile
from app.providers.base import (
    AIProvider,
    ProviderError,
    SYSTEM_PROMPT,
    build_user_prompt,
    extract_error_detail,
    parse_extracted_profile,
    sanitize_secret,
)

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiProvider(AIProvider):
    provider_id = "gemini"

    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
    ) -> ExtractedProfile:
        endpoint = f"{GEMINI_API_BASE}/{self.model}:generateContent"
        # Pass key via header (never URL query param) so it cannot leak in logs or URL traces.
        headers = {
            "x-goog-api-key": self._api_key,
            "Content-Type": "application/json",
        }
        payload: Dict[str, Any] = {
            "systemInstruction": {
                "parts": [{"text": SYSTEM_PROMPT}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": build_user_prompt(input_name, url, page_text)}],
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }

        try:
            response = await self._client.post(endpoint, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                f"gemini request timed out after {self.timeout_sec:.0f}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                sanitize_secret(f"gemini network error: {type(exc).__name__}", self._api_key)
            ) from exc

        if response.status_code >= 400:
            raise ProviderError(
                f"gemini API error ({extract_error_detail(response, self._api_key)})"
            )

        try:
            data = response.json()
            candidates = data["candidates"]
            parts = candidates[0]["content"]["parts"]
            text_chunks = [p["text"] for p in parts if isinstance(p, dict) and "text" in p]
            raw_text = "\n".join(text_chunks).strip()
        except Exception as exc:
            raise ProviderError("gemini returned an unexpected response structure") from exc

        if not raw_text:
            raise ProviderError("gemini returned empty content")

        return parse_extracted_profile(raw_text)
