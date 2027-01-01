"""Google Gemini Generative Language API adapter with Google Search grounding."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.models import ExtractedProfile
from app.providers.base import (
    AIProvider,
    ProviderError,
    SYSTEM_PROMPT,
    WEB_SEARCH_SYSTEM_PROMPT,
    build_user_prompt,
    build_web_search_prompt,
    first_citation_url,
    parse_extracted_profile,
)

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiProvider(AIProvider):
    provider_id = "gemini"

    def _headers(self) -> Dict[str, str]:
        # Pass key via header (never URL query param) so it cannot leak in logs or URL traces.
        return {
            "x-goog-api-key": self._api_key,
            "Content-Type": "application/json",
        }

    def _extract_gemini_text_and_grounding(
        self, data: Dict[str, Any]
    ) -> tuple[str, Optional[str]]:
        try:
            candidate = data["candidates"][0]
            parts = candidate["content"]["parts"]
            text_chunks = [p["text"] for p in parts if isinstance(p, dict) and "text" in p]
            raw_text = "\n".join(text_chunks).strip()
        except Exception as exc:
            raise ProviderError("gemini returned an unexpected response structure") from exc

        if not raw_text:
            raise ProviderError("gemini returned empty content")

        grounding_urls: List[Any] = []
        gm = candidate.get("groundingMetadata")
        if isinstance(gm, dict):
            chunks = gm.get("groundingChunks")
            if isinstance(chunks, list):
                grounding_urls.extend(chunks)

        return raw_text, first_citation_url(grounding_urls)

    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
        context_hints: Optional[Dict[str, str]] = None,
    ) -> ExtractedProfile:
        endpoint = f"{GEMINI_API_BASE}/{self.model}:generateContent"
        payload: Dict[str, Any] = {
            "systemInstruction": {
                "parts": [{"text": SYSTEM_PROMPT}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": build_user_prompt(
                                input_name, url, page_text, context_hints=context_hints
                            )
                        }
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }

        data = await self._post_json(endpoint, headers=self._headers(), payload=payload)
        raw_text, _ = self._extract_gemini_text_and_grounding(data)
        return parse_extracted_profile(raw_text, fallback_source_url=url or None)

    async def search_and_extract_profile(
        self,
        *,
        input_name: str,
        url: str = "",
        context_hints: Optional[Dict[str, str]] = None,
        slug_hint: str = "",
        search_pass: str = "pass1",
        pass1_notes: str = "",
        missing_fields: Optional[List[str]] = None,
    ) -> ExtractedProfile:
        endpoint = f"{GEMINI_API_BASE}/{self.model}:generateContent"
        payload: Dict[str, Any] = {
            "systemInstruction": {
                "parts": [{"text": WEB_SEARCH_SYSTEM_PROMPT}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": build_web_search_prompt(
                                input_name=input_name,
                                url=url,
                                context_hints=context_hints,
                                slug_hint=slug_hint,
                                search_pass=search_pass,
                                pass1_notes=pass1_notes,
                                missing_fields=missing_fields,
                            )
                        }
                    ],
                }
            ],
            "tools": [{"google_search": {}}],
            "generationConfig": {
                "temperature": 0.1,
            },
        }

        data = await self._post_json(endpoint, headers=self._headers(), payload=payload)
        raw_text, grounding_url = self._extract_gemini_text_and_grounding(data)
        return parse_extracted_profile(raw_text, fallback_source_url=grounding_url)
