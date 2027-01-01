"""OpenAI Chat Completions & Responses API (native web search) provider adapter."""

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

OPENAI_CHAT_ENDPOINT = "https://api.openai.com/v1/chat/completions"
OPENAI_RESPONSES_ENDPOINT = "https://api.openai.com/v1/responses"


class OpenAIProvider(AIProvider):
    provider_id = "openai"

    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
        context_hints: Optional[Dict[str, str]] = None,
    ) -> ExtractedProfile:
        return await self._post_openai_compatible(
            OPENAI_CHAT_ENDPOINT,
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
            "tools": [{"type": "web_search_preview"}],
            "instructions": WEB_SEARCH_SYSTEM_PROMPT,
            "input": build_web_search_prompt(
                input_name=input_name,
                url=url,
                context_hints=context_hints,
                slug_hint=slug_hint,
                search_pass=search_pass,
                pass1_notes=pass1_notes,
                missing_fields=missing_fields,
            ),
        }

        data = await self._post_json(
            OPENAI_RESPONSES_ENDPOINT, headers=headers, payload=payload
        )

        # Extract output text from top-level output_text or nested output[].content[]
        raw_text = ""
        citations: List[Any] = []
        if isinstance(data.get("output_text"), str) and data["output_text"].strip():
            raw_text = data["output_text"].strip()

        output_items = data.get("output")
        if isinstance(output_items, list):
            chunks: List[str] = []
            for item in output_items:
                if not isinstance(item, dict):
                    continue
                content_list = item.get("content")
                if not isinstance(content_list, list):
                    continue
                for block in content_list:
                    if not isinstance(block, dict):
                        continue
                    if isinstance(block.get("text"), str):
                        chunks.append(block["text"])
                    anns = block.get("annotations")
                    if isinstance(anns, list):
                        citations.extend(anns)
            if not raw_text and chunks:
                raw_text = "\n".join(chunks).strip()

        if not raw_text:
            raise ProviderError("openai Responses API returned empty output text")

        fallback_url = first_citation_url(citations)
        return parse_extracted_profile(raw_text, fallback_source_url=fallback_url)
