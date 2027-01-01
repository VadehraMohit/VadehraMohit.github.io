"""OpenRouter multi-provider gateway adapter with web-search plugin support."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.models import ExtractedProfile
from app.providers.base import (
    AIProvider,
    ProviderError,
    WEB_SEARCH_SYSTEM_PROMPT,
    build_web_search_prompt,
    first_citation_url,
    parse_extracted_profile,
)

OPENROUTER_CHAT_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"

_OPENROUTER_HEADERS = {
    "HTTP-Referer": "http://127.0.0.1:8000",
    "X-Title": "Profile Filler",
}


class OpenRouterProvider(AIProvider):
    provider_id = "openrouter"

    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
        context_hints: Optional[Dict[str, str]] = None,
    ) -> ExtractedProfile:
        return await self._post_openai_compatible(
            OPENROUTER_CHAT_ENDPOINT,
            input_name=input_name,
            url=url,
            page_text=page_text,
            context_hints=context_hints,
            extra_headers=_OPENROUTER_HEADERS,
            use_json_response_format=True,
        )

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
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            **_OPENROUTER_HEADERS,
        }
        payload: Dict[str, Any] = {
            "model": self.model,
            "temperature": 0.1,
            "plugins": [{"id": "web"}],
            "messages": [
                {"role": "system", "content": WEB_SEARCH_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": build_web_search_prompt(
                        input_name=input_name,
                        url=url,
                        context_hints=context_hints,
                        slug_hint=slug_hint,
                        search_pass=search_pass,
                        pass1_notes=pass1_notes,
                        missing_fields=missing_fields,
                    ),
                },
            ],
        }

        data = await self._post_json(
            OPENROUTER_CHAT_ENDPOINT, headers=headers, payload=payload
        )

        try:
            message = data["choices"][0]["message"]
            content = message["content"]
        except Exception as exc:
            raise ProviderError(
                "openrouter returned an unexpected search response structure"
            ) from exc

        if not isinstance(content, str) or not content.strip():
            raise ProviderError("openrouter returned empty search content")

        citations: List[Any] = []
        if isinstance(message.get("annotations"), list):
            citations.extend(message["annotations"])
        if isinstance(data.get("citations"), list):
            citations.extend(data["citations"])

        fallback_url = first_citation_url(citations)
        return parse_extracted_profile(content, fallback_source_url=fallback_url)
