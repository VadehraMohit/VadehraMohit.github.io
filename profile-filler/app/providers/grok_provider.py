"""xAI Grok provider adapter with native Live Search support."""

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

XAI_CHAT_ENDPOINT = "https://api.x.ai/v1/chat/completions"


class GrokProvider(AIProvider):
    provider_id = "grok"

    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
        context_hints: Optional[Dict[str, str]] = None,
    ) -> ExtractedProfile:
        return await self._post_openai_compatible(
            XAI_CHAT_ENDPOINT,
            input_name=input_name,
            url=url,
            page_text=page_text,
            context_hints=context_hints,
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
        }
        payload: Dict[str, Any] = {
            "model": self.model,
            "temperature": 0.1,
            "search_parameters": {
                "mode": "on",
                "return_citations": True,
            },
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

        data = await self._post_json(XAI_CHAT_ENDPOINT, headers=headers, payload=payload)

        try:
            content = data["choices"][0]["message"]["content"]
        except Exception as exc:
            raise ProviderError("grok returned an unexpected search response structure") from exc

        if not isinstance(content, str) or not content.strip():
            raise ProviderError("grok returned empty search content")

        citations: List[Any] = []
        if isinstance(data.get("citations"), list):
            citations.extend(data["citations"])
        msg = data["choices"][0].get("message", {})
        if isinstance(msg.get("citations"), list):
            citations.extend(msg["citations"])

        fallback_url = first_citation_url(citations)
        return parse_extracted_profile(content, fallback_source_url=fallback_url)
