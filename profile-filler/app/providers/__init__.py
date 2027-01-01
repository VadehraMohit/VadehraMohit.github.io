"""Provider registry and factory."""

from __future__ import annotations

from typing import Dict, Optional, Type

import httpx

from app.providers.base import AIProvider, ProviderError
from app.providers.gemini_provider import GeminiProvider
from app.providers.grok_provider import GrokProvider
from app.providers.openai_provider import OpenAIProvider
from app.providers.openrouter_provider import OpenRouterProvider

PROVIDER_CLASSES: Dict[str, Type[AIProvider]] = {
    "openai": OpenAIProvider,
    "grok": GrokProvider,
    "gemini": GeminiProvider,
    "openrouter": OpenRouterProvider,
}


def create_provider(
    provider_id: str,
    *,
    api_key: str,
    model: str,
    timeout_sec: float = 30.0,
    http_client: Optional[httpx.AsyncClient] = None,
) -> AIProvider:
    cls = PROVIDER_CLASSES.get(provider_id.lower().strip())
    if cls is None:
        raise ValueError(f"Unsupported AI provider: {provider_id!r}")
    return cls(
        api_key=api_key,
        model=model,
        timeout_sec=timeout_sec,
        http_client=http_client,
    )


__all__ = [
    "AIProvider",
    "ProviderError",
    "OpenAIProvider",
    "GrokProvider",
    "GeminiProvider",
    "OpenRouterProvider",
    "PROVIDER_CLASSES",
    "create_provider",
]
