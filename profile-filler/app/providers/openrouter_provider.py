"""OpenRouter multi-provider gateway adapter."""

from __future__ import annotations

from app.models import ExtractedProfile
from app.providers.base import AIProvider

OPENROUTER_CHAT_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"


class OpenRouterProvider(AIProvider):
    provider_id = "openrouter"

    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
    ) -> ExtractedProfile:
        return await self._post_openai_compatible(
            OPENROUTER_CHAT_ENDPOINT,
            input_name=input_name,
            url=url,
            page_text=page_text,
            extra_headers={
                "HTTP-Referer": "http://127.0.0.1:8000",
                "X-Title": "Profile Filler",
            },
            use_json_response_format=True,
        )
