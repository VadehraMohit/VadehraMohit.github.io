"""Atomic row-level batch processor, checkpointing, cancellation, and SSE fan-out."""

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
from app.fetcher import PoliteFetcher
from app.models import (
    FetchOutcome,
    JobSnapshot,
    JobStats,
    JobStatus,
    RowResult,
    RowStatus,
    StartJobRequest,
    UploadResponse,
    utc_now_iso,
)
from app.providers import AIProvider, ProviderError, create_provider
from app.providers.base import sanitize_secret

FetcherFactory = Callable[[StartJobRequest], PoliteFetcher]
ProviderFactory = Callable[[StartJobRequest, str], AIProvider]


def _default_fetcher_factory(req: StartJobRequest) -> PoliteFetcher:
    return PoliteFetcher(
        delay_min_sec=req.delay_min_sec,
        delay_max_sec=req.delay_max_sec,
        respect_robots_txt=req.respect_robots_txt,
        use_playwright_fallback=req.use_playwright_fallback,
        max_retries=req.max_retries,
        request_timeout_sec=min(20.0, req.row_timeout_sec),
    )


def _default_provider_factory(req: StartJobRequest, api_key: str) -> AIProvider:
    return create_provider(
        req.provider,
        api_key=api_key,
        model=req.model,
        timeout_sec=min(30.0, req.row_timeout_sec),
    )


def compute_stats(rows: List[RowResult]) -> JobStats:
    total = len(rows)
    succeeded = sum(1 for r in rows if r.status == RowStatus.SUCCESS)
    blocked = sum(1 for r in rows if r.status == RowStatus.BLOCKED)
    skipped = sum(1 for r in rows if r.status == RowStatus.SKIPPED)
    errors = sum(1 for r in rows if r.status == RowStatus.ERROR)
    completed = succeeded + blocked + skipped + errors
    pending = total - completed
    return JobStats(
        total=total,
        completed=completed,
        succeeded=succeeded,
        blocked=blocked,
        skipped=skipped,
        errors=errors,
        pending=pending,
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
    output_path: Path
    snapshot: JobSnapshot
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: Optional[asyncio.Task[None]] = None
    subscribers: List[asyncio.Queue[Dict[str, Any]]] = field(default_factory=list)


class JobManager:
    """In-memory coordinator for uploaded Excel jobs, checkpointing, and live SSE updates."""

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

        snapshot = JobSnapshot(
            job_id=job_id,
            filename=safe_filename,
            sheet_name=default_sheet,
            name_column=default_insp.detected_name_column,
            url_column=default_insp.detected_url_column,
            status=JobStatus.UPLOADED,
            stats=JobStats(total=default_insp.row_count, pending=default_insp.row_count),
        )
        record = JobRecord(
            job_id=job_id,
            filename=safe_filename,
            job_dir=job_dir,
            source_path=source_path,
            checkpoint_path=job_dir / "checkpoint.json",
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
        return self._jobs.get(job_id)

    def get_snapshot(self, job_id: str) -> Optional[JobSnapshot]:
        record = self._jobs.get(job_id)
        return record.snapshot if record else None

    def _broadcast(self, record: JobRecord, event_type: str, data: Dict[str, Any]) -> None:
        message = {"event": event_type, "data": data}
        for queue in list(record.subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    def _save_checkpoint(self, record: JobRecord) -> None:
        """Persist secret-free JSON checkpoint and incremental Excel workbook atomically."""
        record.snapshot.stats = compute_stats(record.snapshot.rows)
        _write_json_atomic(
            record.checkpoint_path,
            record.snapshot.model_dump(mode="json"),
        )
        write_results_workbook(
            source_path=record.source_path,
            output_path=record.output_path,
            sheet_name=record.snapshot.sheet_name,
            results=record.snapshot.rows,
        )
        record.snapshot.has_output = record.output_path.exists()

    async def start_job(self, job_id: str, req: StartJobRequest) -> JobSnapshot:
        """Validate workbook columns and launch background atomic row processing."""
        record = self._jobs.get(job_id)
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
        )

        rows = [
            RowResult(
                row_index=item.row_index,
                input_name=item.name,
                input_url=item.url,
                status=RowStatus.PENDING,
            )
            for item in input_rows
        ]

        record.cancel_event = asyncio.Event()
        record.snapshot.sheet_name = sheet_name
        record.snapshot.name_column = req.name_column
        record.snapshot.url_column = req.url_column
        record.snapshot.provider = req.provider
        record.snapshot.model = req.model
        record.snapshot.status = JobStatus.RUNNING
        record.snapshot.started_at = utc_now_iso()
        record.snapshot.finished_at = None
        record.snapshot.error_message = None
        record.snapshot.rows = rows
        record.snapshot.stats = compute_stats(rows)

        # Keep the raw secret strictly scoped to the provider instance inside the task.
        raw_api_key = req.api_key.get_secret_value().strip()
        record.task = asyncio.create_task(
            self._run_batch(record, req, raw_api_key),
            name=f"profile-filler-job-{job_id}",
        )
        return record.snapshot

    async def _process_single_row(
        self,
        row: RowResult,
        fetcher: PoliteFetcher,
        provider: AIProvider,
    ) -> None:
        fetch_res = await fetcher.fetch(row.input_url)
        row.http_status = fetch_res.status_code
        row.fetch_method = fetch_res.fetch_method

        if fetch_res.outcome == FetchOutcome.SKIPPED:
            row.status = RowStatus.SKIPPED
            row.notes = fetch_res.reason or "Skipped"
            return

        if fetch_res.outcome == FetchOutcome.BLOCKED:
            row.status = RowStatus.BLOCKED
            row.notes = fetch_res.reason or "Blocked by site"
            return

        if fetch_res.outcome == FetchOutcome.ERROR:
            row.status = RowStatus.ERROR
            row.notes = fetch_res.reason or "Fetch error"
            return

        extracted = await provider.extract_profile(
            input_name=row.input_name,
            url=fetch_res.final_url or fetch_res.url,
            page_text=fetch_res.extracted_text,
        )
        row.extracted_name = extracted.name or (row.input_name or None)
        row.extracted_title = extracted.title
        row.extracted_company = extracted.company
        row.extracted_location = extracted.location
        row.confidence = extracted.confidence
        extra_note = f" ({fetch_res.reason})" if fetch_res.reason else ""
        row.notes = f"{extracted.notes}{extra_note}".strip()
        row.status = RowStatus.SUCCESS

    async def _run_batch(
        self,
        record: JobRecord,
        req: StartJobRequest,
        raw_api_key: str,
    ) -> None:
        fetcher: Optional[PoliteFetcher] = None
        provider: Optional[AIProvider] = None
        try:
            fetcher = self._fetcher_factory(req)
            provider = self._provider_factory(req, raw_api_key)

            # Write initial empty-results checkpoint so partial output exists even if cancelled immediately.
            await asyncio.to_thread(self._save_checkpoint, record)
            self._broadcast(
                record,
                "job_status",
                {
                    "status": record.snapshot.status.value,
                    "stats": record.snapshot.stats.model_dump(mode="json"),
                    "has_output": record.snapshot.has_output,
                },
            )

            for row in record.snapshot.rows:
                if record.cancel_event.is_set():
                    break

                row.status = RowStatus.PROCESSING
                row.updated_at = utc_now_iso()
                self._broadcast(
                    record,
                    "row_update",
                    {
                        "row": row.model_dump(mode="json"),
                        "stats": compute_stats(record.snapshot.rows).model_dump(mode="json"),
                    },
                )

                started = time.monotonic()
                row_task = asyncio.create_task(
                    self._process_single_row(row, fetcher, provider)
                )
                cancel_waiter = asyncio.create_task(record.cancel_event.wait())

                try:
                    done, pending = await asyncio.wait(
                        {row_task, cancel_waiter},
                        timeout=req.row_timeout_sec,
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if cancel_waiter in done and row_task not in done:
                        row_task.cancel()
                        try:
                            await row_task
                        except asyncio.CancelledError:
                            pass
                        row.status = RowStatus.SKIPPED
                        row.notes = "Cancelled by user"
                        break

                    if not done:
                        row_task.cancel()
                        try:
                            await row_task
                        except asyncio.CancelledError:
                            pass
                        row.status = RowStatus.ERROR
                        row.notes = f"Row timed out after {req.row_timeout_sec:.0f}s"
                    else:
                        # Propagate row exception into atomic per-row handler below.
                        await row_task
                except ProviderError as exc:
                    row.status = RowStatus.ERROR
                    row.notes = sanitize_secret(str(exc), raw_api_key)
                except asyncio.CancelledError:
                    row.status = RowStatus.SKIPPED
                    row.notes = "Cancelled by user"
                    raise
                except Exception as exc:
                    row.status = RowStatus.ERROR
                    safe_msg = sanitize_secret(f"{type(exc).__name__}: {exc}", raw_api_key)
                    row.notes = safe_msg[:240]
                finally:
                    cancel_waiter.cancel()
                    try:
                        await cancel_waiter
                    except asyncio.CancelledError:
                        pass
                    row.duration_ms = int((time.monotonic() - started) * 1000)
                    row.updated_at = utc_now_iso()

                # Atomic checkpoint save after every row
                await asyncio.to_thread(self._save_checkpoint, record)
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
            await asyncio.to_thread(self._save_checkpoint, record)
        except asyncio.CancelledError:
            record.snapshot.status = JobStatus.CANCELLED
            record.snapshot.finished_at = utc_now_iso()
            await asyncio.to_thread(self._save_checkpoint, record)
        except Exception as exc:
            record.snapshot.status = JobStatus.FAILED
            record.snapshot.error_message = sanitize_secret(str(exc), raw_api_key)
            record.snapshot.finished_at = utc_now_iso()
            try:
                await asyncio.to_thread(self._save_checkpoint, record)
            except Exception:
                pass
        finally:
            # Wipe secret reference and release network clients cleanly.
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
                    "error_message": record.snapshot.error_message,
                    "finished_at": record.snapshot.finished_at,
                },
            )

    async def cancel_job(self, job_id: str) -> JobSnapshot:
        record = self._jobs.get(job_id)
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
        record = self._jobs.get(job_id)
        if record is None:
            raise KeyError(f"Job '{job_id}' not found.")

        queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=500)
        record.subscribers.append(queue)
        try:
            # Always emit full snapshot first so reconnecting clients synchronize immediately.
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
                    # Heartbeat comment keeps browser EventSource alive across slow rows.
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
