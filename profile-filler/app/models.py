"""Pydantic domain models for extraction, fetching, web search, jobs, and API payloads."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

EnrichmentMode = Literal["auto", "web_search", "direct_fetch"]

APPEND_TARGET = "__append__"
SKIP_TARGET = "__skip__"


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
    source_url: Optional[str] = Field(
        default=None,
        description="Public source URL verifying the extracted profile information",
    )
    public_linkedin_url: Optional[str] = Field(
        default=None,
        description="Resolved public LinkedIn /in/ URL when one is corroborated",
    )
    confidence: Literal["high", "medium", "low"] = Field(
        default="low", description="Extraction confidence rating"
    )
    notes: str = Field(
        default="", description="Brief factual note about evidence or gaps"
    )
    identity_overlap: Optional[bool] = Field(
        default=None,
        description="Whether historical employer or domain overlap was confirmed",
    )
    aggregator_only: Optional[bool] = Field(
        default=None,
        description="Whether the match relies only on a people-directory aggregator",
    )
    data_conflict: Optional[bool] = Field(
        default=None,
        description="Whether the stored URL or identity evidence conflicts",
    )

    @field_validator(
        "name",
        "title",
        "company",
        "location",
        "source_url",
        "public_linkedin_url",
        mode="before",
    )
    @classmethod
    def _empty_to_none(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        text = str(value).strip()
        if not text or text.lower() in {"null", "none", "n/a", "unknown", "not found"}:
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


class TargetColumnMapping(BaseModel):
    """Controls where each extracted field is written in the output Excel workbook.

    Each value may be:
    - '__append__' (default): append/update the standard 'Extracted ...' column
    - '__skip__': omit writing this field
    - An existing column header name in the target worksheet (e.g. 'Location found')
    """

    name: str = Field(default=APPEND_TARGET)
    title: str = Field(default=APPEND_TARGET)
    company: str = Field(default=APPEND_TARGET)
    location: str = Field(default=APPEND_TARGET)

    @field_validator("name", "title", "company", "location", mode="before")
    @classmethod
    def _normalize_target(cls, value: Any) -> str:
        if value is None:
            return APPEND_TARGET
        text = str(value).strip()
        return text if text else APPEND_TARGET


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
    context_hints: Dict[str, str] = Field(default_factory=dict)
    status: RowStatus = RowStatus.PENDING
    extracted_name: Optional[str] = None
    extracted_title: Optional[str] = None
    extracted_company: Optional[str] = None
    extracted_location: Optional[str] = None
    source_url: Optional[str] = None
    public_linkedin_url: Optional[str] = None
    confidence: Optional[Literal["high", "medium", "low"]] = None
    notes: str = ""
    http_status: Optional[int] = None
    fetch_method: Optional[str] = None
    enrichment_method: Optional[str] = None
    duration_ms: Optional[int] = None
    updated_at: Optional[str] = None
    normalized_url: Optional[str] = None
    url_type: Optional[str] = None
    verification_status: Optional[str] = None
    changed_vs_jobadder: Optional[str] = None
    pass_resolved: Optional[str] = None
    data_conflict: Optional[bool] = None
    identity_overlap: Optional[bool] = None
    current_pass: Optional[str] = None
    batch_number: Optional[int] = None


class StartJobRequest(BaseModel):
    """Request payload to start processing an uploaded workbook."""

    sheet_name: Optional[str] = None
    name_column: Optional[str] = None
    url_column: Optional[str] = None
    context_columns: List[str] = Field(default_factory=list)
    target_columns: TargetColumnMapping = Field(default_factory=TargetColumnMapping)
    enrichment_mode: EnrichmentMode = Field(default="auto")
    provider: Literal["openai", "grok", "gemini", "openrouter"]
    model: str = Field(..., min_length=1, max_length=128)
    api_key: SecretStr = Field(..., description="BYO API key kept strictly in memory")
    delay_min_sec: float = Field(default=2.0, ge=0.0, le=60.0)
    delay_max_sec: float = Field(default=4.5, ge=0.0, le=120.0)
    respect_robots_txt: bool = Field(default=True)
    use_playwright_fallback: bool = Field(default=False)
    row_timeout_sec: float = Field(default=90.0, ge=5.0, le=180.0)
    max_retries: int = Field(default=3, ge=0, le=5)
    max_rows: int = Field(default=0, ge=0, le=100000)
    excel_flush_interval: int = Field(default=10, ge=1, le=500)
    enable_two_pass: bool = Field(default=True)
    batch_size: int = Field(default=50, ge=1, le=100)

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

    @model_validator(mode="after")
    def _validate_inputs_for_mode(self) -> "StartJobRequest":
        has_url = bool(self.url_column and self.url_column.strip())
        has_name = bool(self.name_column and self.name_column.strip())
        if self.enrichment_mode == "direct_fetch" and not has_url:
            raise ValueError("URL column is required in Direct Fetch mode.")
        if not has_url and not has_name:
            raise ValueError("Select at least a URL column or a Name column.")
        return self


class ResumeJobRequest(BaseModel):
    """Resume a cancelled, failed, or pilot-limited job from its last checkpoint."""

    api_key: SecretStr = Field(..., description="BYO API key re-supplied in memory only")
    provider: Optional[Literal["openai", "grok", "gemini", "openrouter"]] = None
    model: Optional[str] = Field(default=None, min_length=1, max_length=128)
    enrichment_mode: Optional[EnrichmentMode] = None
    max_rows: Optional[int] = Field(default=None, ge=0, le=100000)
    excel_flush_interval: Optional[int] = Field(default=None, ge=1, le=500)
    enable_two_pass: Optional[bool] = None
    batch_size: Optional[int] = Field(default=None, ge=1, le=100)
    delay_min_sec: Optional[float] = Field(default=None, ge=0.0, le=60.0)
    delay_max_sec: Optional[float] = Field(default=None, ge=0.0, le=120.0)
    respect_robots_txt: Optional[bool] = None
    use_playwright_fallback: Optional[bool] = None
    row_timeout_sec: Optional[float] = Field(default=None, ge=5.0, le=180.0)
    max_retries: Optional[int] = Field(default=None, ge=0, le=5)

    @field_validator("api_key")
    @classmethod
    def _non_empty_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("API key must not be empty")
        return value


class JobStats(BaseModel):
    total: int = 0
    completed: int = 0
    succeeded: int = 0
    blocked: int = 0
    skipped: int = 0
    errors: int = 0
    pending: int = 0
    verified: int = 0
    partial: int = 0
    unverified: int = 0
    pass1_resolved: int = 0
    pass2_resolved: int = 0
    unresolved: int = 0
    data_conflicts: int = 0
    current_batch: int = 0
    total_batches: int = 0


class JobRunSettings(BaseModel):
    """Non-secret runtime parameters persisted in checkpoint.json to support seamless resume."""

    delay_min_sec: float = 2.0
    delay_max_sec: float = 4.5
    respect_robots_txt: bool = True
    use_playwright_fallback: bool = False
    row_timeout_sec: float = 90.0
    max_retries: int = 3
    max_rows: int = 0
    excel_flush_interval: int = 10
    enable_two_pass: bool = True
    batch_size: int = 50


class JobSnapshot(BaseModel):
    """Public, secret-free snapshot of a job's state."""

    job_id: str
    filename: str
    sheet_name: str
    name_column: Optional[str] = None
    url_column: Optional[str] = None
    context_columns: List[str] = Field(default_factory=list)
    target_columns: TargetColumnMapping = Field(default_factory=TargetColumnMapping)
    enrichment_mode: EnrichmentMode = "auto"
    provider: Optional[str] = None
    model: Optional[str] = None
    settings: JobRunSettings = Field(default_factory=JobRunSettings)
    status: JobStatus = JobStatus.UPLOADED
    created_at: str = Field(default_factory=utc_now_iso)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    has_output: bool = False
    can_resume: bool = False
    error_message: Optional[str] = None
    stats: JobStats = Field(default_factory=JobStats)
    rows: List[RowResult] = Field(default_factory=list)
    url_hygiene: Dict[str, Any] = Field(default_factory=dict)
    current_pass: Optional[str] = None
    current_batch: int = 0


class SheetInspection(BaseModel):
    sheet_name: str
    headers: List[str]
    row_count: int
    detected_name_column: Optional[str] = None
    detected_url_column: Optional[str] = None
    detected_context_columns: List[str] = Field(default_factory=list)
    detected_target_columns: Dict[str, Optional[str]] = Field(default_factory=dict)
    empty_columns: List[str] = Field(default_factory=list)
    linkedin_url_ratio: float = 0.0
    recommended_enrichment_mode: EnrichmentMode = "auto"
    preview_rows: List[Dict[str, str]] = Field(default_factory=list)
    url_hygiene: Dict[str, Any] = Field(default_factory=dict)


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
    supports_web_search: bool = True
