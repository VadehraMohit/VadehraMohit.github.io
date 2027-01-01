"""Pydantic domain models for extraction, fetching, jobs, and API payloads."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RowStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCESS = "success"
    BLOCKED = "blocked"
    SKIPPED = "skipped"
    ERROR = "error"


class JobStatus(str, Enum):
    UPLOADED = "uploaded"
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class ExtractedProfile(BaseModel):
    """Structured profile fields returned by every AI provider adapter."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: Optional[str] = Field(default=None, description="Full person name")
    title: Optional[str] = Field(default=None, description="Current job title or role")
    company: Optional[str] = Field(
        default=None, description="Current company or organization"
    )
    location: Optional[str] = Field(
        default=None, description="City, region, or country"
    )
    confidence: Literal["high", "medium", "low"] = Field(
        default="low", description="Extraction confidence rating"
    )
    notes: str = Field(
        default="", description="Brief factual note about evidence or gaps"
    )

    @field_validator("name", "title", "company", "location", mode="before")
    @classmethod
    def _empty_to_none(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        text = str(value).strip()
        if not text or text.lower() in {"null", "none", "n/a", "unknown"}:
            return None
        return text

    @field_validator("confidence", mode="before")
    @classmethod
    def _normalize_confidence(cls, value: Any) -> str:
        if value is None:
            return "low"
        norm = str(value).strip().lower()
        if norm in {"high", "medium", "low"}:
            return norm
        return "low"

    @field_validator("notes", mode="before")
    @classmethod
    def _normalize_notes(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()


class FetchOutcome(str, Enum):
    OK = "ok"
    BLOCKED = "blocked"
    SKIPPED = "skipped"
    ERROR = "error"


class FetchResult(BaseModel):
    """Result of fetching and cleaning a single public URL."""

    outcome: FetchOutcome
    url: str
    final_url: Optional[str] = None
    status_code: Optional[int] = None
    page_title: Optional[str] = None
    extracted_text: str = ""
    fetch_method: Literal["httpx", "playwright", "none"] = "none"
    reason: str = ""


class RowResult(BaseModel):
    """Per-row state stored in checkpoints and streamed to the UI over SSE."""

    row_index: int  # 1-based Excel data row number (row 2 = first data row under header)
    input_name: str = ""
    input_url: str = ""
    status: RowStatus = RowStatus.PENDING
    extracted_name: Optional[str] = None
    extracted_title: Optional[str] = None
    extracted_company: Optional[str] = None
    extracted_location: Optional[str] = None
    confidence: Optional[Literal["high", "medium", "low"]] = None
    notes: str = ""
    http_status: Optional[int] = None
    fetch_method: Optional[str] = None
    duration_ms: Optional[int] = None
    updated_at: Optional[str] = None


class StartJobRequest(BaseModel):
    """Request payload to start processing an uploaded workbook."""

    sheet_name: Optional[str] = None
    name_column: Optional[str] = None
    url_column: str = Field(..., min_length=1)
    provider: Literal["openai", "grok", "gemini", "openrouter"]
    model: str = Field(..., min_length=1, max_length=128)
    api_key: SecretStr = Field(..., description="BYO API key kept strictly in memory")
    delay_min_sec: float = Field(default=2.0, ge=0.0, le=60.0)
    delay_max_sec: float = Field(default=4.5, ge=0.0, le=120.0)
    respect_robots_txt: bool = Field(default=True)
    use_playwright_fallback: bool = Field(default=False)
    row_timeout_sec: float = Field(default=45.0, ge=5.0, le=180.0)
    max_retries: int = Field(default=3, ge=0, le=5)

    @field_validator("api_key")
    @classmethod
    def _non_empty_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("API key must not be empty")
        return value

    @field_validator("delay_max_sec")
    @classmethod
    def _max_gte_min(cls, value: float, info: Any) -> float:
        min_val = info.data.get("delay_min_sec", 0.0)
        if value < min_val:
            return min_val
        return value


class JobStats(BaseModel):
    total: int = 0
    completed: int = 0
    succeeded: int = 0
    blocked: int = 0
    skipped: int = 0
    errors: int = 0
    pending: int = 0


class JobSnapshot(BaseModel):
    """Public, secret-free snapshot of a job's state."""

    job_id: str
    filename: str
    sheet_name: str
    name_column: Optional[str] = None
    url_column: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    status: JobStatus = JobStatus.UPLOADED
    created_at: str = Field(default_factory=utc_now_iso)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    has_output: bool = False
    error_message: Optional[str] = None
    stats: JobStats = Field(default_factory=JobStats)
    rows: List[RowResult] = Field(default_factory=list)


class SheetInspection(BaseModel):
    sheet_name: str
    headers: List[str]
    row_count: int
    detected_name_column: Optional[str] = None
    detected_url_column: Optional[str] = None
    preview_rows: List[Dict[str, str]] = Field(default_factory=list)


class UploadResponse(BaseModel):
    job_id: str
    filename: str
    sheets: List[SheetInspection]
    default_sheet: str


class ProviderInfo(BaseModel):
    id: str
    label: str
    description: str
    api_key_placeholder: str
    docs_url: str
    default_model: str
    models: List[str]
    supports_custom_model: bool = True
