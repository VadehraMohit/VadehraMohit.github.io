"""OpenAI Chat Completions provider adapter."""

from __future__ import annotations

from app.models import ExtractedProfile
from app.providers.base import AIProvider

OPENAI_CHAT_ENDPOINT = "https://api.openai.com/v1/chat/completions"


class OpenAIProvider(AIProvider):
    provider_id = "openai"

    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
    ) -> ExtractedProfile:
        return await self._post_openai_compatible(
            OPENAI_CHAT_ENDPOINT,
            input_name=input_name,
            url=url,
            page_text=page_text,
            use_json_response_format=True,
        )
