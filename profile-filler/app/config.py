"""Application configuration, runtime paths, and AI provider catalog."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple


APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
STATIC_DIR = APP_DIR / "static"
SAMPLE_FILE_PATH = PROJECT_ROOT / "sample_profiles.xlsx"
SAMPLE_CANDIDATES_PATH = PROJECT_ROOT / "sample_candidates.xlsx"


def get_runtime_dir() -> Path:
    """Return the runtime directory for temporary uploads, checkpoints, and outputs."""
    override = os.environ.get("PROFILE_FILLER_RUNTIME_DIR")
    base = Path(override) if override else PROJECT_ROOT / "runtime"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_jobs_dir() -> Path:
    jobs_dir = get_runtime_dir() / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    return jobs_dir


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    description: str
    api_key_placeholder: str
    docs_url: str
    default_model: str
    models: Tuple[str, ...]
    supports_custom_model: bool = True


PROVIDER_CATALOG: Dict[str, ProviderSpec] = {
    "openai": ProviderSpec(
        id="openai",
        label="OpenAI",
        description="GPT-4o / GPT-4.1 models via api.openai.com",
        api_key_placeholder="sk-...",
        docs_url="https://platform.openai.com/api-keys",
        default_model="gpt-4o-mini",
        models=(
            "gpt-4o-mini",
            "gpt-4o",
            "gpt-4.1-mini",
            "gpt-4.1",
        ),
    ),
    "grok": ProviderSpec(
        id="grok",
        label="xAI Grok",
        description="Grok models via api.x.ai",
        api_key_placeholder="xai-...",
        docs_url="https://console.x.ai/",
        default_model="grok-3-mini",
        models=(
            "grok-3-mini",
            "grok-3",
            "grok-2-latest",
        ),
    ),
    "gemini": ProviderSpec(
        id="gemini",
        label="Google Gemini",
        description="Gemini models via generativelanguage.googleapis.com",
        api_key_placeholder="AIza...",
        docs_url="https://aistudio.google.com/apikey",
        default_model="gemini-2.5-flash",
        models=(
            "gemini-2.5-flash",
            "gemini-2.0-flash",
            "gemini-2.5-pro",
        ),
    ),
    "openrouter": ProviderSpec(
        id="openrouter",
        label="OpenRouter",
        description="Multi-provider gateway via openrouter.ai",
        api_key_placeholder="sk-or-v1-...",
        docs_url="https://openrouter.ai/keys",
        default_model="openai/gpt-4o-mini",
        models=(
            "openai/gpt-4o-mini",
            "anthropic/claude-3.5-haiku",
            "google/gemini-2.5-flash",
            "x-ai/grok-3-mini",
        ),
    ),
}

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_USER_AGENT = (
    "ProfileFiller/1.0 (+https://local.profile-filler; polite-public-reader)"
)
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
MAX_PAGE_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_EXTRACTED_TEXT_CHARS = 8000


def list_provider_specs() -> List[ProviderSpec]:
    return list(PROVIDER_CATALOG.values())
