"""Tests for atomic row-level isolation, checkpointing, and cancellation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import openpyxl
import pytest

from pydantic import SecretStr

from app.models import (
    ExtractedProfile,
    FetchOutcome,
    FetchResult,
    JobStatus,
    RowStatus,
    StartJobRequest,
)
from app.processor import JobManager
from app.providers.base import AIProvider, ProviderError
from tests.conftest import build_xlsx_bytes


class _FakeFetcher:
    def __init__(self, responses: dict[str, FetchResult | Exception], delay_sec: float = 0.0) -> None:
        self._responses = responses
        self._delay_sec = delay_sec

    async def aclose(self) -> None:
        return None

    async def fetch(self, raw_url: str) -> FetchResult:
        if self._delay_sec:
            await asyncio.sleep(self._delay_sec)
        if not raw_url:
            return FetchResult(outcome=FetchOutcome.SKIPPED, url="", reason="Missing or invalid URL")
        entry = self._responses[raw_url]
        if isinstance(entry, Exception):
            raise entry
        return entry


class _FakeProvider(AIProvider):
    provider_id = "openai"

    def __init__(self, api_key: str, model: str, fail_on_url: str | None = None) -> None:
        super().__init__(api_key=api_key, model=model)
        self._fail_on_url = fail_on_url

    async def extract_profile(self, *, input_name: str, url: str, page_text: str) -> ExtractedProfile:
        if self._fail_on_url and url == self._fail_on_url:
            raise ProviderError(f"Simulated upstream failure for {self._api_key}")
        return ExtractedProfile(
            name=input_name or "Extracted Person",
            title="Staff Engineer",
            company="Example Corp",
            location="Sydney, AU",
            confidence="high",
            notes="Extracted cleanly",
        )


@pytest.mark.asyncio
async def test_atomic_row_isolation_and_secret_free_checkpoints(tmp_path: Path) -> None:
    secret_key = "sk-never-write-me-to-disk-777"
    xlsx_bytes = build_xlsx_bytes(
        headers=["Full Name", "Profile URL"],
        rows=[
            ["Good One", "https://example.org/ok-1"],
            ["Blocked Page", "https://example.org/blocked"],
            ["Crash Row", "https://example.org/crash"],
            ["AI Failure", "https://example.org/ai-fail"],
            ["Missing Link", ""],
            ["Good Two", "https://example.org/ok-2"],
        ],
    )

    fake_responses: dict[str, FetchResult | Exception] = {
        "https://example.org/ok-1": FetchResult(
            outcome=FetchOutcome.OK,
            url="https://example.org/ok-1",
            status_code=200,
            extracted_text="Good One is Staff Engineer at Example Corp.",
            fetch_method="httpx",
        ),
        "https://example.org/blocked": FetchResult(
            outcome=FetchOutcome.BLOCKED,
            url="https://example.org/blocked",
            status_code=403,
            reason="Access forbidden (HTTP 403)",
            fetch_method="httpx",
        ),
        "https://example.org/crash": RuntimeError("Unexpected parser crash"),
        "https://example.org/ai-fail": FetchResult(
            outcome=FetchOutcome.OK,
            url="https://example.org/ai-fail",
            status_code=200,
            extracted_text="Valid page text that triggers AI error.",
            fetch_method="httpx",
        ),
        "https://example.org/ok-2": FetchResult(
            outcome=FetchOutcome.OK,
            url="https://example.org/ok-2",
            status_code=200,
            extracted_text="Good Two is Staff Engineer at Example Corp.",
            fetch_method="httpx",
        ),
    }

    manager = JobManager(
        jobs_root=tmp_path / "jobs",
        fetcher_factory=lambda _req: _FakeFetcher(fake_responses),  # type: ignore[arg-type]
        provider_factory=lambda req, key: _FakeProvider(
            api_key=key,
            model=req.model,
            fail_on_url="https://example.org/ai-fail",
        ),
    )

    upload = manager.create_job_from_upload("batch.xlsx", xlsx_bytes)
    req = StartJobRequest(
        sheet_name=upload.default_sheet,
        name_column="Full Name",
        url_column="Profile URL",
        provider="openai",
        model="gpt-4o-mini",
        api_key=secret_key,  # type: ignore[arg-type]
        delay_min_sec=0.0,
        delay_max_sec=0.0,
    )
    await manager.start_job(upload.job_id, req)

    record = manager.get_job(upload.job_id)
    assert record is not None and record.task is not None
    await record.task

    snap = manager.get_snapshot(upload.job_id)
    assert snap is not None
    assert snap.status == JobStatus.COMPLETED
    assert snap.stats.total == 6
    assert snap.stats.succeeded == 2
    assert snap.stats.blocked == 1
    assert snap.stats.skipped == 1
    assert snap.stats.errors == 2

    statuses = [r.status for r in snap.rows]
    assert statuses == [
        RowStatus.SUCCESS,
        RowStatus.BLOCKED,
        RowStatus.ERROR,
        RowStatus.ERROR,
        RowStatus.SKIPPED,
        RowStatus.SUCCESS,
    ]

    # Checkpoint JSON and output Excel must exist and NEVER contain the API key.
    assert record.checkpoint_path.exists()
    ckpt_text = record.checkpoint_path.read_text(encoding="utf-8")
    assert secret_key not in ckpt_text
    ckpt_data = json.loads(ckpt_text)
    assert ckpt_data["status"] == "completed"
    assert len(ckpt_data["rows"]) == 6

    assert record.output_path.exists()
    wb = openpyxl.load_workbook(record.output_path)
    try:
        ws = wb["Contacts"]
        # Row 7 = Good Two (second good row after 4 non-success rows) must still be populated.
        assert ws.cell(row=7, column=4).value == "Staff Engineer"
        # Row 5 = AI failure note must have secret redacted.
        ai_note = str(ws.cell(row=5, column=9).value or "")
        assert secret_key not in ai_note
    finally:
        wb.close()


@pytest.mark.asyncio
async def test_cancellation_stops_batch_and_preserves_partial_excel(tmp_path: Path) -> None:
    xlsx_bytes = build_xlsx_bytes(
        headers=["Full Name", "Profile URL"],
        rows=[
            ["Person 1", "https://example.org/1"],
            ["Person 2", "https://example.org/2"],
            ["Person 3", "https://example.org/3"],
            ["Person 4", "https://example.org/4"],
        ],
    )
    responses = {
        f"https://example.org/{i}": FetchResult(
            outcome=FetchOutcome.OK,
            url=f"https://example.org/{i}",
            status_code=200,
            extracted_text=f"Person {i} bio",
            fetch_method="httpx",
        )
        for i in range(1, 5)
    }

    manager = JobManager(
        jobs_root=tmp_path / "jobs",
        fetcher_factory=lambda _req: _FakeFetcher(responses, delay_sec=0.15),  # type: ignore[arg-type]
        provider_factory=lambda req, key: _FakeProvider(api_key=key, model=req.model),
    )

    upload = manager.create_job_from_upload("cancel_test.xlsx", xlsx_bytes)
    req = StartJobRequest(
        sheet_name=upload.default_sheet,
        name_column="Full Name",
        url_column="Profile URL",
        provider="openai",
        model="gpt-4o-mini",
        api_key="sk-test-cancel",  # type: ignore[arg-type]
        delay_min_sec=0.0,
        delay_max_sec=0.0,
    )
    await manager.start_job(upload.job_id, req)

    # Allow row 1 to finish, then cancel before all 4 rows complete.
    await asyncio.sleep(0.22)
    cancelled_snap = await manager.cancel_job(upload.job_id)

    assert cancelled_snap.status == JobStatus.CANCELLED
    assert cancelled_snap.has_output is True
    assert cancelled_snap.stats.succeeded >= 1
    assert cancelled_snap.stats.succeeded < 4

    record = manager.get_job(upload.job_id)
    assert record is not None and record.output_path.exists()


@pytest.mark.asyncio
async def test_row_timeout_isolation_continues_batch(tmp_path: Path) -> None:
    xlsx_bytes = build_xlsx_bytes(
        headers=["Full Name", "Profile URL"],
        rows=[
            ["Slow Row", "https://example.org/slow"],
            ["Fast Row", "https://example.org/fast"],
        ],
    )

    class _SlowThenFastFetcher:
        async def aclose(self) -> None:
            return None

        async def fetch(self, raw_url: str) -> FetchResult:
            if "slow" in raw_url:
                await asyncio.sleep(2.0)
            return FetchResult(
                outcome=FetchOutcome.OK,
                url=raw_url,
                status_code=200,
                extracted_text="Fast Row is Staff Engineer at Example Corp.",
                fetch_method="httpx",
            )

    manager = JobManager(
        jobs_root=tmp_path / "jobs",
        fetcher_factory=lambda _req: _SlowThenFastFetcher(),  # type: ignore[arg-type]
        provider_factory=lambda req, key: _FakeProvider(api_key=key, model=req.model),
    )

    upload = manager.create_job_from_upload("timeout_test.xlsx", xlsx_bytes)
    req = StartJobRequest.model_construct(
        sheet_name=upload.default_sheet,
        name_column="Full Name",
        url_column="Profile URL",
        provider="openai",
        model="gpt-4o-mini",
        api_key=SecretStr("sk-timeout-test"),
        delay_min_sec=0.0,
        delay_max_sec=0.0,
        respect_robots_txt=False,
        use_playwright_fallback=False,
        row_timeout_sec=0.15,
        max_retries=0,
    )
    await manager.start_job(upload.job_id, req)
    record = manager.get_job(upload.job_id)
    assert record is not None and record.task is not None
    await record.task

    snap = manager.get_snapshot(upload.job_id)
    assert snap is not None
    assert snap.status == JobStatus.COMPLETED
    assert snap.rows[0].status == RowStatus.ERROR
    assert "timed out" in snap.rows[0].notes.lower()
    assert snap.rows[1].status == RowStatus.SUCCESS

