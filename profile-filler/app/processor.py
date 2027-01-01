"""Atomic row-level batch processor, auto web-search routing, batched checkpoints, and resume."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

from app.config import get_jobs_dir
from app.excel_io import (
    inspect_workbook,
    read_input_rows,
    write_results_workbook,
)
from app.fetcher import (
    PoliteFetcher,
    extract_url_slug_hint,
    is_likely_login_walled_url,
    normalize_url,
)
from app.identity import (
    apply_identity_guards,
    changed_vs_jobadder,
    merge_pass_results,
    needs_pass2,
    verification_status,
)
from app.models import ExtractedProfile
from app.url_hygiene import normalize_profile_url, summarize_url_hygiene
from app.models import (
    EnrichmentMode,
    FetchOutcome,
    JobRunSettings,
    JobSnapshot,
    JobStats,
    JobStatus,
    ResumeJobRequest,
    RowResult,
    RowStatus,
    StartJobRequest,
    TargetColumnMapping,
    UploadResponse,
    utc_now_iso,
)
from app.providers import AIProvider, ProviderError, create_provider
from app.providers.base import sanitize_secret

FetcherFactory = Callable[[JobRunSettings], PoliteFetcher]
ProviderFactory = Callable[[str, str, str, float], AIProvider]


def _default_fetcher_factory(settings: JobRunSettings) -> PoliteFetcher:
    return PoliteFetcher(
        delay_min_sec=settings.delay_min_sec,
        delay_max_sec=settings.delay_max_sec,
        respect_robots_txt=settings.respect_robots_txt,
        use_playwright_fallback=settings.use_playwright_fallback,
        max_retries=settings.max_retries,
        request_timeout_sec=min(20.0, settings.row_timeout_sec),
    )


def _default_provider_factory(
    provider_id: str, api_key: str, model: str, timeout_sec: float
) -> AIProvider:
    return create_provider(
        provider_id,
        api_key=api_key,
        model=model,
        timeout_sec=timeout_sec,
    )


def compute_stats(rows: List[RowResult], batch_size: int = 50) -> JobStats:
    total = len(rows)
    succeeded = sum(1 for r in rows if r.status == RowStatus.SUCCESS)
    blocked = sum(1 for r in rows if r.status == RowStatus.BLOCKED)
    skipped = sum(1 for r in rows if r.status == RowStatus.SKIPPED)
    errors = sum(1 for r in rows if r.status == RowStatus.ERROR)
    completed = succeeded + blocked + skipped + errors
    pending = total - completed
    verified = sum(1 for r in rows if r.verification_status == "Verified")
    partial = sum(1 for r in rows if r.verification_status == "Partial")
    unverified = sum(1 for r in rows if r.verification_status == "Unverified")
    pass1_resolved = sum(1 for r in rows if r.pass_resolved == "Pass 1")
    pass2_resolved = sum(1 for r in rows if r.pass_resolved == "Pass 2")
    unresolved = sum(1 for r in rows if r.pass_resolved == "Unresolved")
    data_conflicts = sum(1 for r in rows if r.data_conflict)
    size = max(1, batch_size)
    total_batches = (total + size - 1) // size if total else 0
    current_batch = min(total_batches, (completed // size) + (1 if pending else 0)) if total else 0
    return JobStats(
        total=total,
        completed=completed,
        succeeded=succeeded,
        blocked=blocked,
        skipped=skipped,
        errors=errors,
        pending=pending,
        verified=verified,
        partial=partial,
        unverified=unverified,
        pass1_resolved=pass1_resolved,
        pass2_resolved=pass2_resolved,
        unresolved=unresolved,
        data_conflicts=data_conflicts,
        current_batch=current_batch,
        total_batches=total_batches,
    )


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".tmp_ckpt_", suffix=".json", dir=str(path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


@dataclass
class JobRecord:
    job_id: str
    filename: str
    job_dir: Path
    source_path: Path
    checkpoint_path: Path
    jsonl_path: Path
    output_path: Path
    snapshot: JobSnapshot
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: Optional[asyncio.Task[None]] = None
    subscribers: List[asyncio.Queue[Dict[str, Any]]] = field(default_factory=list)
    excel_flush_count: int = 0


class JobManager:
    """In-memory coordinator for uploaded Excel jobs, checkpointing, resume, and SSE updates."""

    def __init__(
        self,
        *,
        jobs_root: Optional[Path] = None,
        fetcher_factory: Optional[FetcherFactory] = None,
        provider_factory: Optional[ProviderFactory] = None,
    ) -> None:
        self._jobs_root = jobs_root
        self._fetcher_factory = fetcher_factory or _default_fetcher_factory
        self._provider_factory = provider_factory or _default_provider_factory
        self._jobs: Dict[str, JobRecord] = {}

    def _base_dir(self) -> Path:
        root = self._jobs_root or get_jobs_dir()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _try_load_from_disk(self, job_id: str) -> Optional[JobRecord]:
        """Rehydrate a job record from checkpoint.json on disk (supports resume after restart)."""
        job_dir = self._base_dir() / job_id
        ckpt_path = job_dir / "checkpoint.json"
        src_path = job_dir / "input.xlsx"
        if not ckpt_path.exists() or not src_path.exists():
            return None
        try:
            raw = json.loads(ckpt_path.read_text(encoding="utf-8"))
            snapshot = JobSnapshot.model_validate(raw)
        except Exception:
            return None

        # Normalize any row left mid-flight before a crash back to pending.
        for r in snapshot.rows:
            if r.status == RowStatus.PROCESSING:
                r.status = RowStatus.PENDING
        if snapshot.status == JobStatus.RUNNING:
            snapshot.status = JobStatus.CANCELLED
        snapshot.stats = compute_stats(
            snapshot.rows, batch_size=snapshot.settings.batch_size
        )
        output_path = job_dir / "output.xlsx"
        snapshot.has_output = output_path.exists()
        snapshot.can_resume = snapshot.stats.pending > 0 and snapshot.status != JobStatus.RUNNING

        record = JobRecord(
            job_id=job_id,
            filename=snapshot.filename,
            job_dir=job_dir,
            source_path=src_path,
            checkpoint_path=ckpt_path,
            jsonl_path=job_dir / "checkpoint.jsonl",
            output_path=output_path,
            snapshot=snapshot,
        )
        self._jobs[job_id] = record
        return record

    def create_job_from_upload(self, filename: str, content: bytes) -> UploadResponse:
        """Persist uploaded .xlsx into a job workspace, inspect sheets, and register the job."""
        job_id = uuid.uuid4().hex[:12]
        job_dir = self._base_dir() / job_id
        job_dir.mkdir(parents=True, exist_ok=True)

        safe_filename = Path(filename or "uploaded.xlsx").name
        if not safe_filename.lower().endswith(".xlsx"):
            safe_filename = f"{safe_filename}.xlsx"

        source_path = job_dir / "input.xlsx"
        source_path.write_bytes(content)

        sheets, default_sheet = inspect_workbook(source_path)
        default_insp = next(s for s in sheets if s.sheet_name == default_sheet)

        default_targets = TargetColumnMapping(
            name=default_insp.detected_target_columns.get("name") or "__append__",
            title=default_insp.detected_target_columns.get("title") or "__append__",
            company=default_insp.detected_target_columns.get("company") or "__append__",
            location=default_insp.detected_target_columns.get("location") or "__append__",
        )

        snapshot = JobSnapshot(
            job_id=job_id,
            filename=safe_filename,
            sheet_name=default_sheet,
            name_column=default_insp.detected_name_column,
            url_column=default_insp.detected_url_column,
            context_columns=list(default_insp.detected_context_columns),
            target_columns=default_targets,
            enrichment_mode=default_insp.recommended_enrichment_mode,
            status=JobStatus.UPLOADED,
            stats=JobStats(total=default_insp.row_count, pending=default_insp.row_count),
            url_hygiene=dict(default_insp.url_hygiene or {}),
        )
        record = JobRecord(
            job_id=job_id,
            filename=safe_filename,
            job_dir=job_dir,
            source_path=source_path,
            checkpoint_path=job_dir / "checkpoint.json",
            jsonl_path=job_dir / "checkpoint.jsonl",
            output_path=job_dir / "output.xlsx",
            snapshot=snapshot,
        )
        self._jobs[job_id] = record

        return UploadResponse(
            job_id=job_id,
            filename=safe_filename,
            sheets=sheets,
            default_sheet=default_sheet,
        )

    def get_job(self, job_id: str) -> Optional[JobRecord]:
        record = self._jobs.get(job_id)
        if record is None:
            record = self._try_load_from_disk(job_id)
        return record

    def get_snapshot(self, job_id: str) -> Optional[JobSnapshot]:
        record = self.get_job(job_id)
        return record.snapshot if record else None

    def _broadcast(self, record: JobRecord, event_type: str, data: Dict[str, Any]) -> None:
        message = {"event": event_type, "data": data}
        for queue in list(record.subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    def _save_checkpoint(self, record: JobRecord, *, flush_excel: bool = True) -> None:
        """Persist secret-free JSON checkpoint every row and flush Excel in batches or at end."""
        record.snapshot.stats = compute_stats(
            record.snapshot.rows, batch_size=record.snapshot.settings.batch_size
        )
        record.snapshot.can_resume = (
            record.snapshot.stats.pending > 0
            and record.snapshot.status != JobStatus.RUNNING
        )
        _write_json_atomic(
            record.checkpoint_path,
            record.snapshot.model_dump(mode="json"),
        )
        if flush_excel:
            write_results_workbook(
                source_path=record.source_path,
                output_path=record.output_path,
                sheet_name=record.snapshot.sheet_name,
                results=record.snapshot.rows,
                target_columns=record.snapshot.target_columns,
            )
            record.excel_flush_count += 1
        record.snapshot.has_output = record.output_path.exists()

    def _append_jsonl(self, record: JobRecord, row: RowResult) -> None:
        record.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        with record.jsonl_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row.model_dump(mode="json"), ensure_ascii=False) + "\n")

    async def start_job(self, job_id: str, req: StartJobRequest) -> JobSnapshot:
        """Validate workbook columns and launch background atomic row processing."""
        record = self.get_job(job_id)
        if record is None:
            raise KeyError(f"Job '{job_id}' not found.")
        if record.snapshot.status == JobStatus.RUNNING:
            raise RuntimeError("Job is already running.")

        sheet_name = req.sheet_name or record.snapshot.sheet_name
        _, input_rows = read_input_rows(
            record.source_path,
            sheet_name=sheet_name,
            url_column=req.url_column,
            name_column=req.name_column,
            context_columns=req.context_columns,
        )

        rows = []
        for item in input_rows:
            hygiene = normalize_profile_url(item.url)
            rows.append(
                RowResult(
                    row_index=item.row_index,
                    input_name=item.name,
                    input_url=item.url,
                    context_hints=item.context_hints,
                    status=RowStatus.PENDING,
                    normalized_url=hygiene.normalized or item.url,
                    url_type=hygiene.url_type,
                )
            )
        record.snapshot.url_hygiene = summarize_url_hygiene(
            [item.url for item in input_rows]
        ).as_dict()

        settings = JobRunSettings(
            delay_min_sec=req.delay_min_sec,
            delay_max_sec=req.delay_max_sec,
            respect_robots_txt=req.respect_robots_txt,
            use_playwright_fallback=req.use_playwright_fallback,
            row_timeout_sec=req.row_timeout_sec,
            max_retries=req.max_retries,
            max_rows=req.max_rows,
            excel_flush_interval=req.excel_flush_interval,
            enable_two_pass=req.enable_two_pass,
            batch_size=req.batch_size,
        )

        record.cancel_event = asyncio.Event()
        record.excel_flush_count = 0
        record.snapshot.sheet_name = sheet_name
        record.snapshot.name_column = req.name_column
        record.snapshot.url_column = req.url_column
        record.snapshot.context_columns = list(req.context_columns)
        record.snapshot.target_columns = req.target_columns
        record.snapshot.enrichment_mode = req.enrichment_mode
        record.snapshot.provider = req.provider
        record.snapshot.model = req.model
        record.snapshot.settings = settings
        record.snapshot.status = JobStatus.RUNNING
        record.snapshot.started_at = utc_now_iso()
        record.snapshot.finished_at = None
        record.snapshot.error_message = None
        record.snapshot.can_resume = False
        record.snapshot.rows = rows
        record.snapshot.stats = compute_stats(rows, batch_size=settings.batch_size)

        raw_api_key = req.api_key.get_secret_value().strip()
        record.task = asyncio.create_task(
            self._run_batch(record, raw_api_key, batch_limit=req.max_rows),
            name=f"profile-filler-job-{job_id}",
        )
        return record.snapshot

    async def resume_job(self, job_id: str, req: ResumeJobRequest) -> JobSnapshot:
        """Resume a job from its last checkpoint, processing only remaining PENDING rows."""
        record = self.get_job(job_id)
        if record is None:
            raise KeyError(f"Job '{job_id}' not found.")
        if record.snapshot.status == JobStatus.RUNNING:
            raise RuntimeError("Job is already running.")
        if not record.snapshot.rows:
            raise ValueError("Job has not been started yet; use Start Extraction first.")

        # Reset any row interrupted in PROCESSING back to PENDING.
        for r in record.snapshot.rows:
            if r.status == RowStatus.PROCESSING:
                r.status = RowStatus.PENDING

        pending_count = sum(1 for r in record.snapshot.rows if r.status == RowStatus.PENDING)
        if pending_count == 0:
            raise ValueError("All rows in this job are already completed.")

        if req.provider is not None:
            record.snapshot.provider = req.provider
        if req.model is not None:
            record.snapshot.model = req.model
        if req.enrichment_mode is not None:
            record.snapshot.enrichment_mode = req.enrichment_mode

        if not record.snapshot.provider or not record.snapshot.model:
            raise ValueError("Provider and model must be specified to resume.")

        s = record.snapshot.settings
        if req.delay_min_sec is not None:
            s.delay_min_sec = req.delay_min_sec
        if req.delay_max_sec is not None:
            s.delay_max_sec = max(s.delay_min_sec, req.delay_max_sec)
        if req.respect_robots_txt is not None:
            s.respect_robots_txt = req.respect_robots_txt
        if req.use_playwright_fallback is not None:
            s.use_playwright_fallback = req.use_playwright_fallback
        if req.row_timeout_sec is not None:
            s.row_timeout_sec = req.row_timeout_sec
        if req.max_retries is not None:
            s.max_retries = req.max_retries
        if req.excel_flush_interval is not None:
            s.excel_flush_interval = req.excel_flush_interval
        if req.enable_two_pass is not None:
            s.enable_two_pass = req.enable_two_pass
        if req.batch_size is not None:
            s.batch_size = req.batch_size

        # Default on resume is 0 (process all remaining pending rows) unless caller passes a new pilot limit.
        batch_limit = req.max_rows if req.max_rows is not None else 0
        s.max_rows = batch_limit

        record.cancel_event = asyncio.Event()
        record.snapshot.status = JobStatus.RUNNING
        record.snapshot.finished_at = None
        record.snapshot.error_message = None
        record.snapshot.can_resume = False
        record.snapshot.stats = compute_stats(
            record.snapshot.rows, batch_size=record.snapshot.settings.batch_size
        )

        raw_api_key = req.api_key.get_secret_value().strip()
        record.task = asyncio.create_task(
            self._run_batch(record, raw_api_key, batch_limit=batch_limit),
            name=f"profile-filler-resume-{job_id}",
        )
        return record.snapshot

    def _apply_profile_to_row(
        self,
        row: RowResult,
        profile: ExtractedProfile,
        *,
        enrichment_method: str,
        pass_resolved: str,
        route_note: str = "",
    ) -> None:
        row.extracted_name = profile.name or (row.input_name or None)
        row.extracted_title = profile.title
        row.extracted_company = profile.company
        row.extracted_location = profile.location
        row.source_url = profile.source_url
        row.public_linkedin_url = profile.public_linkedin_url
        row.confidence = profile.confidence
        row.identity_overlap = profile.identity_overlap
        row.data_conflict = bool(profile.data_conflict)
        row.enrichment_method = enrichment_method
        prefix = f"[{route_note}] " if route_note else ""
        row.notes = f"{prefix}{profile.notes}".strip()
        row.verification_status = verification_status(
            row.extracted_title, row.extracted_company, row.extracted_location
        )
        row.changed_vs_jobadder = changed_vs_jobadder(
            title=row.extracted_title,
            company=row.extracted_company,
            location=row.extracted_location,
            hints=row.context_hints,
        )
        if row.verification_status == "Unverified":
            row.pass_resolved = "Unresolved"
        else:
            row.pass_resolved = pass_resolved
        row.status = RowStatus.SUCCESS

    async def _search_once(
        self,
        row: RowResult,
        provider: AIProvider,
        *,
        search_pass: str,
        pass1_notes: str = "",
        missing_fields: Optional[List[str]] = None,
    ) -> ExtractedProfile:
        lookup_url = row.normalized_url or row.input_url
        slug_hint = extract_url_slug_hint(lookup_url or row.input_url)
        extracted = await provider.search_and_extract_profile(
            input_name=row.input_name,
            url=lookup_url,
            context_hints=row.context_hints,
            slug_hint=slug_hint,
            search_pass=search_pass,
            pass1_notes=pass1_notes,
            missing_fields=missing_fields,
        )
        return apply_identity_guards(
            extracted,
            input_name=row.input_name,
            input_url=lookup_url or row.input_url,
            context_hints=row.context_hints,
        )

    async def _enrich_via_web_search(
        self,
        row: RowResult,
        provider: AIProvider,
        *,
        route_note: str = "",
        enable_two_pass: bool = True,
    ) -> None:
        if not row.input_name.strip() and not row.input_url.strip() and not row.context_hints:
            row.status = RowStatus.SKIPPED
            row.enrichment_method = "none"
            row.notes = "Missing name, URL, and context hints"
            return

        hygiene = normalize_profile_url(row.input_url)
        row.normalized_url = hygiene.normalized or row.input_url
        row.url_type = hygiene.url_type
        row.current_pass = "Pass 1"
        pass1 = await self._search_once(row, provider, search_pass="pass1")
        resolved_pass = "Pass 1"
        final_profile = pass1

        if enable_two_pass and needs_pass2(pass1):
            row.current_pass = "Pass 2"
            missing = [
                label
                for label, value in (
                    ("title", pass1.title),
                    ("company", pass1.company),
                    ("location", pass1.location),
                )
                if not value
            ]
            pass2 = await self._search_once(
                row,
                provider,
                search_pass="pass2",
                pass1_notes=pass1.notes,
                missing_fields=missing,
            )
            final_profile = merge_pass_results(pass1, pass2)
            # Re-apply guards on the merged profile so aggregator/conflict caps still hold.
            final_profile = apply_identity_guards(
                final_profile,
                input_name=row.input_name,
                input_url=row.normalized_url or row.input_url,
                context_hints=row.context_hints,
            )
            if verification_status(
                final_profile.title, final_profile.company, final_profile.location
            ) != "Unverified":
                resolved_pass = "Pass 2"
            else:
                resolved_pass = "Unresolved"

        self._apply_profile_to_row(
            row,
            final_profile,
            enrichment_method="web_search",
            pass_resolved=resolved_pass,
            route_note=route_note,
        )
        row.current_pass = None

    async def _process_single_row(
        self,
        row: RowResult,
        mode: EnrichmentMode,
        fetcher: PoliteFetcher,
        provider: AIProvider,
        enable_two_pass: bool = True,
    ) -> None:
        if mode == "web_search":
            await self._enrich_via_web_search(
                row, provider, enable_two_pass=enable_two_pass
            )
            return

        if mode == "auto":
            # Route known login-walled URLs (e.g. LinkedIn / LinkedIn Recruiter) directly to public web search.
            walled, wall_reason = is_likely_login_walled_url(row.input_url)
            if walled:
                if row.input_name.strip() or row.context_hints:
                    await self._enrich_via_web_search(
                        row,
                        provider,
                        route_note=f"Web search fallback ({wall_reason})",
                        enable_two_pass=enable_two_pass,
                    )
                    return
                row.status = RowStatus.BLOCKED
                row.enrichment_method = "none"
                row.notes = f"{wall_reason}; provide a Name or context column for web-search enrichment"
                return

            # If URL is missing/invalid in auto mode but a Name hint exists, enrich via public web search.
            if not normalize_url(row.input_url) and row.input_name.strip():
                await self._enrich_via_web_search(
                    row,
                    provider,
                    route_note="Web search (no public URL)",
                    enable_two_pass=enable_two_pass,
                )
                return

        # Polite direct public URL fetch (used in direct_fetch mode and for public URLs in auto mode)
        fetch_res = await fetcher.fetch(row.input_url)
        row.http_status = fetch_res.status_code
        row.fetch_method = fetch_res.fetch_method

        if fetch_res.outcome == FetchOutcome.SKIPPED:
            row.status = RowStatus.SKIPPED
            row.enrichment_method = "none"
            row.notes = fetch_res.reason or "Skipped"
            return

        if fetch_res.outcome == FetchOutcome.BLOCKED:
            if mode == "auto" and (row.input_name.strip() or row.context_hints):
                await self._enrich_via_web_search(
                    row,
                    provider,
                    route_note=f"Web search fallback after block ({fetch_res.reason})",
                    enable_two_pass=enable_two_pass,
                )
                return
            row.status = RowStatus.BLOCKED
            row.enrichment_method = "none"
            row.notes = fetch_res.reason or "Blocked by site"
            return

        if fetch_res.outcome == FetchOutcome.ERROR:
            row.status = RowStatus.ERROR
            row.enrichment_method = "none"
            row.notes = fetch_res.reason or "Fetch error"
            return

        final_url = fetch_res.final_url or fetch_res.url
        extracted = await provider.extract_profile(
            input_name=row.input_name,
            url=final_url,
            page_text=fetch_res.extracted_text,
            context_hints=row.context_hints,
        )
        extracted.source_url = extracted.source_url or final_url
        guarded = apply_identity_guards(
            extracted,
            input_name=row.input_name,
            input_url=final_url,
            context_hints=row.context_hints,
        )
        extra_note = f" ({fetch_res.reason})" if fetch_res.reason else ""
        if extra_note:
            guarded.notes = f"{guarded.notes}{extra_note}".strip()
        resolved = (
            "Pass 1"
            if verification_status(guarded.title, guarded.company, guarded.location)
            != "Unverified"
            else "Unresolved"
        )
        self._apply_profile_to_row(
            row,
            guarded,
            enrichment_method=fetch_res.fetch_method,
            pass_resolved=resolved,
        )

    async def _run_batch(
        self,
        record: JobRecord,
        raw_api_key: str,
        *,
        batch_limit: int = 0,
    ) -> None:
        settings = record.snapshot.settings
        mode = record.snapshot.enrichment_mode
        flush_interval = max(1, settings.excel_flush_interval)
        fetcher: Optional[PoliteFetcher] = None
        provider: Optional[AIProvider] = None
        processed_this_run = 0
        pending_excel_dirty = False

        try:
            fetcher = self._fetcher_factory(settings)
            provider = self._provider_factory(
                record.snapshot.provider or "openai",
                raw_api_key,
                record.snapshot.model or "gpt-4o-mini",
                min(90.0 if settings.enable_two_pass else 45.0, settings.row_timeout_sec),
            )

            # Save initial JSON checkpoint (flush Excel immediately only if output doesn't exist yet)
            await asyncio.to_thread(
                self._save_checkpoint,
                record,
                flush_excel=not record.output_path.exists(),
            )
            self._broadcast(
                record,
                "job_status",
                {
                    "status": record.snapshot.status.value,
                    "stats": record.snapshot.stats.model_dump(mode="json"),
                    "has_output": record.snapshot.has_output,
                    "can_resume": False,
                },
            )

            for row in record.snapshot.rows:
                if row.status != RowStatus.PENDING:
                    continue
                if batch_limit > 0 and processed_this_run >= batch_limit:
                    break
                if record.cancel_event.is_set():
                    break

                row.status = RowStatus.PROCESSING
                row.updated_at = utc_now_iso()
                self._broadcast(
                    record,
                    "row_update",
                    {
                        "row": row.model_dump(mode="json"),
                        "stats": compute_stats(
                            record.snapshot.rows,
                            batch_size=settings.batch_size,
                        ).model_dump(mode="json"),
                    },
                )

                started = time.monotonic()
                row_timeout = settings.row_timeout_sec
                if settings.enable_two_pass:
                    row_timeout = min(180.0, max(row_timeout, row_timeout * 2))
                row.batch_number = (
                    ((processed_this_run) // max(1, settings.batch_size)) + 1
                )
                record.snapshot.current_batch = row.batch_number or 1
                row_task = asyncio.create_task(
                    self._process_single_row(
                        row,
                        mode,
                        fetcher,
                        provider,
                        enable_two_pass=settings.enable_two_pass,
                    )
                )
                cancel_waiter = asyncio.create_task(record.cancel_event.wait())

                try:
                    done, _ = await asyncio.wait(
                        {row_task, cancel_waiter},
                        timeout=row_timeout,
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if cancel_waiter in done and row_task not in done:
                        row_task.cancel()
                        try:
                            await row_task
                        except asyncio.CancelledError:
                            pass
                        # Leave cancelled in-flight row PENDING so Resume picks it up cleanly!
                        row.status = RowStatus.PENDING
                        row.notes = "Paused by user cancel (ready to resume)"
                        break

                    if not done:
                        row_task.cancel()
                        try:
                            await row_task
                        except asyncio.CancelledError:
                            pass
                        row.status = RowStatus.ERROR
                        row.notes = f"Row timed out after {row_timeout:.0f}s"
                    else:
                        await row_task
                except ProviderError as exc:
                    row.status = RowStatus.ERROR
                    row.notes = sanitize_secret(str(exc), raw_api_key)
                except asyncio.CancelledError:
                    row.status = RowStatus.PENDING
                    row.notes = "Paused by user cancel (ready to resume)"
                    raise
                except Exception as exc:
                    row.status = RowStatus.ERROR
                    safe_msg = sanitize_secret(f"{type(exc).__name__}: {exc}", raw_api_key)
                    row.notes = safe_msg[:240]
                finally:
                    if row.status != RowStatus.SUCCESS and not row.pass_resolved:
                        row.current_pass = None
                    cancel_waiter.cancel()
                    try:
                        await cancel_waiter
                    except asyncio.CancelledError:
                        pass
                    row.duration_ms = int((time.monotonic() - started) * 1000)
                    row.updated_at = utc_now_iso()

                processed_this_run += 1
                pending_excel_dirty = True
                batch_size = max(1, settings.batch_size)
                should_flush_excel = (processed_this_run % flush_interval) == 0 or (
                    processed_this_run % batch_size == 0
                )

                # Always checkpoint JSON atomically per row; append JSONL; batch Excel writes.
                await asyncio.to_thread(
                    self._save_checkpoint, record, flush_excel=should_flush_excel
                )
                await asyncio.to_thread(self._append_jsonl, record, row)
                if should_flush_excel:
                    pending_excel_dirty = False

                self._broadcast(
                    record,
                    "row_update",
                    {
                        "row": row.model_dump(mode="json"),
                        "stats": record.snapshot.stats.model_dump(mode="json"),
                        "has_output": record.snapshot.has_output,
                    },
                )

            if record.cancel_event.is_set():
                record.snapshot.status = JobStatus.CANCELLED
            else:
                record.snapshot.status = JobStatus.COMPLETED
            record.snapshot.finished_at = utc_now_iso()
            await asyncio.to_thread(
                self._save_checkpoint,
                record,
                flush_excel=pending_excel_dirty or not record.output_path.exists(),
            )
        except asyncio.CancelledError:
            record.snapshot.status = JobStatus.CANCELLED
            record.snapshot.finished_at = utc_now_iso()
            await asyncio.to_thread(self._save_checkpoint, record, flush_excel=True)
        except Exception as exc:
            record.snapshot.status = JobStatus.FAILED
            record.snapshot.error_message = sanitize_secret(str(exc), raw_api_key)
            record.snapshot.finished_at = utc_now_iso()
            try:
                await asyncio.to_thread(self._save_checkpoint, record, flush_excel=True)
            except Exception:
                pass
        finally:
            raw_api_key = ""
            if provider is not None:
                await provider.aclose()
            if fetcher is not None:
                await fetcher.aclose()

            self._broadcast(
                record,
                "done",
                {
                    "status": record.snapshot.status.value,
                    "stats": record.snapshot.stats.model_dump(mode="json"),
                    "has_output": record.snapshot.has_output,
                    "can_resume": record.snapshot.can_resume,
                    "error_message": record.snapshot.error_message,
                    "finished_at": record.snapshot.finished_at,
                },
            )

    async def cancel_job(self, job_id: str) -> JobSnapshot:
        record = self.get_job(job_id)
        if record is None:
            raise KeyError(f"Job '{job_id}' not found.")
        record.cancel_event.set()
        if record.task and not record.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(record.task), timeout=5.0)
            except asyncio.TimeoutError:
                record.task.cancel()
                try:
                    await record.task
                except asyncio.CancelledError:
                    pass
        elif record.snapshot.status == JobStatus.RUNNING:
            record.snapshot.status = JobStatus.CANCELLED
            record.snapshot.finished_at = utc_now_iso()
        return record.snapshot

    async def subscribe(self, job_id: str) -> AsyncIterator[str]:
        """Yield SSE-formatted frames for a job until it finishes or client disconnects."""
        record = self.get_job(job_id)
        if record is None:
            raise KeyError(f"Job '{job_id}' not found.")

        queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=1000)
        record.subscribers.append(queue)
        try:
            yield _format_sse("snapshot", record.snapshot.model_dump(mode="json"))

            if record.snapshot.status in {
                JobStatus.COMPLETED,
                JobStatus.CANCELLED,
                JobStatus.FAILED,
            }:
                yield _format_sse(
                    "done",
                    {
                        "status": record.snapshot.status.value,
                        "stats": record.snapshot.stats.model_dump(mode="json"),
                        "has_output": record.snapshot.has_output,
                        "can_resume": record.snapshot.can_resume,
                        "error_message": record.snapshot.error_message,
                        "finished_at": record.snapshot.finished_at,
                    },
                )
                return

            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield _format_sse(msg["event"], msg["data"])
                    if msg["event"] == "done":
                        break
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    if record.snapshot.status in {
                        JobStatus.COMPLETED,
                        JobStatus.CANCELLED,
                        JobStatus.FAILED,
                    }:
                        yield _format_sse(
                            "done",
                            {
                                "status": record.snapshot.status.value,
                                "stats": record.snapshot.stats.model_dump(mode="json"),
                                "has_output": record.snapshot.has_output,
                                "can_resume": record.snapshot.can_resume,
                                "error_message": record.snapshot.error_message,
                                "finished_at": record.snapshot.finished_at,
                            },
                        )
                        break
        finally:
            if queue in record.subscribers:
                record.subscribers.remove(queue)

    async def shutdown(self) -> None:
        """Cancel any active jobs cleanly on server shutdown."""
        for record in list(self._jobs.values()):
            if record.task and not record.task.done():
                record.cancel_event.set()
                record.task.cancel()
                try:
                    await record.task
                except asyncio.CancelledError:
                    pass


def _format_sse(event_name: str, data: Dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event_name}\ndata: {payload}\n\n"
