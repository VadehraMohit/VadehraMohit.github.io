"""xAI Grok provider adapter (OpenAI-compatible REST endpoint)."""

from __future__ import annotations

from app.models import ExtractedProfile
from app.providers.base import AIProvider

XAI_CHAT_ENDPOINT = "https://api.x.ai/v1/chat/completions"


class GrokProvider(AIProvider):
    provider_id = "grok"

    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
    ) -> ExtractedProfile:
        return await self._post_openai_compatible(
            XAI_CHAT_ENDPOINT,
            input_name=input_name,
            url=url,
            page_text=page_text,
            use_json_response_format=True,
        )
