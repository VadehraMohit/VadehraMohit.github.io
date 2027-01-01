"""Tests for atomic isolation, auto web-search routing, batched flushing, pilot limits, and resume."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Dict, List, Optional

import openpyxl
import pytest
from pydantic import SecretStr

from app.models import (
    ExtractedProfile,
    FetchOutcome,
    FetchResult,
    JobStatus,
    ResumeJobRequest,
    RowStatus,
    StartJobRequest,
    TargetColumnMapping,
)
from app.processor import JobManager
from app.providers.base import AIProvider, ProviderError
from tests.conftest import build_xlsx_bytes


class _FakeFetcher:
    def __init__(
        self,
        responses: dict[str, FetchResult | Exception],
        delay_sec: float = 0.0,
    ) -> None:
        self._responses = responses
        self._delay_sec = delay_sec
        self.fetched_urls: List[str] = []

    async def aclose(self) -> None:
        return None

    async def fetch(self, raw_url: str) -> FetchResult:
        self.fetched_urls.append(raw_url)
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

    def __init__(
        self,
        api_key: str,
        model: str,
        fail_on_url: str | None = None,
    ) -> None:
        super().__init__(api_key=api_key, model=model)
        self._fail_on_url = fail_on_url
        self.direct_calls: List[Dict[str, object]] = []
        self.search_calls: List[Dict[str, object]] = []

    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
        context_hints: Optional[Dict[str, str]] = None,
    ) -> ExtractedProfile:
        self.direct_calls.append({"name": input_name, "url": url, "hints": context_hints})
        if self._fail_on_url and url == self._fail_on_url:
            raise ProviderError(f"Simulated upstream failure for {self._api_key}")
        company = (context_hints or {}).get("JobAdder employer") or "Example Corp"
        return ExtractedProfile(
            name=input_name or "Extracted Person",
            title="Staff Engineer",
            company=company,
            location="Sydney, AU",
            source_url=url,
            confidence="high",
            notes="Extracted cleanly",
        )

    async def search_and_extract_profile(
        self,
        *,
        input_name: str,
        url: str = "",
        context_hints: Optional[Dict[str, str]] = None,
        slug_hint: str = "",
        search_pass: str = "pass1",
        pass1_notes: str = "",
        missing_fields: Optional[List[str]] = None,
    ) -> ExtractedProfile:
        self.search_calls.append(
            {
                "name": input_name,
                "url": url,
                "hints": context_hints,
                "slug": slug_hint,
                "search_pass": search_pass,
            }
        )
        company = (context_hints or {}).get("JobAdder employer") or "CleanGrid Energy"
        return ExtractedProfile(
            name=input_name or "Searched Person",
            title="Director of Renewables",
            company=company,
            location="Austin, TX",
            source_url="https://cleangrid.example/team",
            confidence="high",
            notes="Verified via public web search",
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
        fetcher_factory=lambda _s: _FakeFetcher(fake_responses),  # type: ignore[arg-type]
        provider_factory=lambda _pid, key, model, _t: _FakeProvider(
            api_key=key,
            model=model,
            fail_on_url="https://example.org/ai-fail",
        ),
    )

    upload = manager.create_job_from_upload("batch.xlsx", xlsx_bytes)
    req = StartJobRequest(
        sheet_name=upload.default_sheet,
        name_column="Full Name",
        url_column="Profile URL",
        enrichment_mode="direct_fetch",
        provider="openai",
        model="gpt-4o-mini",
        api_key=SecretStr(secret_key),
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
        headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
        col_idx = {h: i + 1 for i, h in enumerate(headers)}
        assert ws.cell(row=7, column=col_idx["Extracted Title"]).value == "Staff Engineer"
        ai_note = str(ws.cell(row=5, column=col_idx["Notes"]).value or "")
        assert secret_key not in ai_note
    finally:
        wb.close()


@pytest.mark.asyncio
async def test_auto_mode_routes_linkedin_recruiter_and_blocked_pages_to_web_search(
    tmp_path: Path,
) -> None:
    xlsx_bytes = build_xlsx_bytes(
        headers=["Candidate", "JobAdder employer", "JobAdder LinkedIn"],
        rows=[
            ["Public Bio", "Acme Corp", "https://example.org/public-bio"],
            ["LinkedIn In", "SunGrid", "https://www.linkedin.com/in/linkedin-in-123"],
            [
                "Recruiter Row",
                "WindCo",
                "https://www.linkedin.com/recruiter/profile/12345,PTS,PTS",
            ],
            ["Blocked Site", "SolarCo", "https://blocked.example/profile"],
        ],
        sheet_name="US",
    )

    fake_fetcher = _FakeFetcher(
        {
            "https://example.org/public-bio": FetchResult(
                outcome=FetchOutcome.OK,
                url="https://example.org/public-bio",
                status_code=200,
                extracted_text="Public Bio works at Acme Corp.",
                fetch_method="httpx",
            ),
            "https://blocked.example/profile": FetchResult(
                outcome=FetchOutcome.BLOCKED,
                url="https://blocked.example/profile",
                status_code=403,
                reason="Access forbidden (HTTP 403)",
                fetch_method="httpx",
            ),
        }
    )
    fake_provider_holder: list[_FakeProvider] = []

    def make_provider(_pid: str, key: str, model: str, _t: float) -> _FakeProvider:
        p = _FakeProvider(api_key=key, model=model)
        fake_provider_holder.append(p)
        return p

    manager = JobManager(
        jobs_root=tmp_path / "jobs",
        fetcher_factory=lambda _s: fake_fetcher,  # type: ignore[arg-type]
        provider_factory=make_provider,
    )

    upload = manager.create_job_from_upload("mixed.xlsx", xlsx_bytes)
    req = StartJobRequest(
        sheet_name="US",
        name_column="Candidate",
        url_column="JobAdder LinkedIn",
        context_columns=["JobAdder employer"],
        enrichment_mode="auto",
        provider="openai",
        model="gpt-4o-mini",
        api_key=SecretStr("sk-auto-test"),
        delay_min_sec=0.0,
        delay_max_sec=0.0,
    )
    await manager.start_job(upload.job_id, req)
    record = manager.get_job(upload.job_id)
    assert record is not None and record.task is not None
    await record.task

    snap = manager.get_snapshot(upload.job_id)
    assert snap is not None
    assert snap.stats.succeeded == 4
    # LinkedIn URLs must NEVER be hit directly by the HTTP fetcher in auto mode!
    assert fake_fetcher.fetched_urls == [
        "https://example.org/public-bio",
        "https://blocked.example/profile",
    ]
    provider = fake_provider_holder[0]
    assert len(provider.direct_calls) == 1
    assert len(provider.search_calls) == 3
    assert provider.search_calls[0]["hints"] == {"JobAdder employer": "SunGrid"}
    assert "linkedin-in-123" in str(provider.search_calls[0]["slug"])
    assert snap.rows[0].enrichment_method == "httpx"
    assert snap.rows[1].enrichment_method == "web_search"
    assert snap.rows[2].enrichment_method == "web_search"
    assert snap.rows[3].enrichment_method == "web_search"
    assert snap.rows[1].source_url == "https://cleangrid.example/team"


@pytest.mark.asyncio
async def test_batched_excel_flush_pilot_limit_and_resume_from_disk(tmp_path: Path) -> None:
    xlsx_bytes = build_xlsx_bytes(
        headers=["Candidate", "Location found", "Job title found", "Employer found"],
        rows=[[f"Candidate {i}", None, None, None] for i in range(1, 8)],
        sheet_name="US",
    )

    jobs_root = tmp_path / "jobs"
    manager1 = JobManager(
        jobs_root=jobs_root,
        fetcher_factory=lambda _s: _FakeFetcher({}),  # type: ignore[arg-type]
        provider_factory=lambda _pid, key, model, _t: _FakeProvider(api_key=key, model=model),
    )

    upload = manager1.create_job_from_upload("pilot.xlsx", xlsx_bytes)
    req = StartJobRequest(
        sheet_name="US",
        name_column="Candidate",
        url_column=None,
        target_columns=TargetColumnMapping(
            name="__skip__",
            title="Job title found",
            company="Employer found",
            location="Location found",
        ),
        enrichment_mode="web_search",
        provider="gemini",
        model="gemini-2.5-flash",
        api_key=SecretStr("AIza-pilot-key"),
        delay_min_sec=0.0,
        delay_max_sec=0.0,
        max_rows=2,
        excel_flush_interval=3,
    )
    await manager1.start_job(upload.job_id, req)
    rec1 = manager1.get_job(upload.job_id)
    assert rec1 is not None and rec1.task is not None
    await rec1.task

    snap1 = manager1.get_snapshot(upload.job_id)
    assert snap1 is not None
    assert snap1.status == JobStatus.COMPLETED
    assert snap1.stats.succeeded == 2
    assert snap1.stats.pending == 5
    assert snap1.can_resume is True
    # Initial flush + final flush = 2 writes (not 3) for 2 rows with interval=3
    assert rec1.excel_flush_count == 2

    # Simulate a fresh server instance resuming from checkpoint.json on disk!
    search_counts: list[int] = []

    def make_resume_provider(_pid: str, key: str, model: str, _t: float) -> _FakeProvider:
        p = _FakeProvider(api_key=key, model=model)
        search_counts.append(0)
        orig = p.search_and_extract_profile

        async def wrapped(**kwargs):
            search_counts[-1] += 1
            return await orig(**kwargs)

        p.search_and_extract_profile = wrapped  # type: ignore[method-assign]
        return p

    manager2 = JobManager(
        jobs_root=jobs_root,
        fetcher_factory=lambda _s: _FakeFetcher({}),  # type: ignore[arg-type]
        provider_factory=make_resume_provider,
    )

    resumed_snap = await manager2.resume_job(
        upload.job_id,
        ResumeJobRequest(api_key=SecretStr("AIza-resume-key"), excel_flush_interval=3),
    )
    assert resumed_snap.status == JobStatus.RUNNING
    rec2 = manager2.get_job(upload.job_id)
    assert rec2 is not None and rec2.task is not None
    await rec2.task

    final_snap = manager2.get_snapshot(upload.job_id)
    assert final_snap is not None
    assert final_snap.status == JobStatus.COMPLETED
    assert final_snap.stats.succeeded == 7
    assert final_snap.stats.pending == 0
    assert final_snap.can_resume is False
    # Must have processed ONLY the 5 remaining pending rows, skipping the 2 already completed!
    assert search_counts == [5]
    # 5 resumed rows with flush interval 3 -> flush at row 3 + final flush at row 5 = 2 writes!
    assert rec2.excel_flush_count == 2

    wb = openpyxl.load_workbook(rec2.output_path)
    try:
        ws = wb["US"]
        assert ws.cell(row=2, column=2).value == "Austin, TX"
        assert ws.cell(row=8, column=3).value == "Director of Renewables"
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
        fetcher_factory=lambda _s: _FakeFetcher(responses, delay_sec=0.15),  # type: ignore[arg-type]
        provider_factory=lambda _pid, key, model, _t: _FakeProvider(api_key=key, model=model),
    )

    upload = manager.create_job_from_upload("cancel_test.xlsx", xlsx_bytes)
    req = StartJobRequest(
        sheet_name=upload.default_sheet,
        name_column="Full Name",
        url_column="Profile URL",
        enrichment_mode="direct_fetch",
        provider="openai",
        model="gpt-4o-mini",
        api_key=SecretStr("sk-test-cancel"),
        delay_min_sec=0.0,
        delay_max_sec=0.0,
    )
    await manager.start_job(upload.job_id, req)

    await asyncio.sleep(0.22)
    cancelled_snap = await manager.cancel_job(upload.job_id)

    assert cancelled_snap.status == JobStatus.CANCELLED
    assert cancelled_snap.has_output is True
    assert cancelled_snap.can_resume is True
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
        fetcher_factory=lambda _s: _SlowThenFastFetcher(),  # type: ignore[arg-type]
        provider_factory=lambda _pid, key, model, _t: _FakeProvider(api_key=key, model=model),
    )

    upload = manager.create_job_from_upload("timeout_test.xlsx", xlsx_bytes)
    req = StartJobRequest.model_construct(
        sheet_name=upload.default_sheet,
        name_column="Full Name",
        url_column="Profile URL",
        context_columns=[],
        target_columns=TargetColumnMapping(),
        enrichment_mode="direct_fetch",
        provider="openai",
        model="gpt-4o-mini",
        api_key=SecretStr("sk-timeout-test"),
        delay_min_sec=0.0,
        delay_max_sec=0.0,
        respect_robots_txt=False,
        use_playwright_fallback=False,
        row_timeout_sec=0.15,
        max_retries=0,
        max_rows=0,
        excel_flush_interval=10,
        enable_two_pass=False,
        batch_size=50,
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


class _TwoPassProvider(_FakeProvider):
    async def search_and_extract_profile(
        self,
        *,
        input_name: str,
        url: str = "",
        context_hints: Optional[Dict[str, str]] = None,
        slug_hint: str = "",
        search_pass: str = "pass1",
        pass1_notes: str = "",
        missing_fields: Optional[List[str]] = None,
    ) -> ExtractedProfile:
        self.search_calls.append(
            {
                "name": input_name,
                "url": url,
                "hints": context_hints,
                "slug": slug_hint,
                "search_pass": search_pass,
            }
        )
        company = (context_hints or {}).get("JobAdder employer") or "SunGrid LLC"
        if search_pass == "pass1":
            return ExtractedProfile(
                name=input_name,
                title=None,
                company=company,
                location="Austin, TX",
                source_url="https://sungrid.example/about",
                confidence="medium",
                notes="Pass 1 found employer and location only",
            )
        return ExtractedProfile(
            name=input_name,
            title="Project Director",
            company=company,
            location="Austin, TX",
            source_url="https://sungrid.example/team",
            public_linkedin_url="https://www.linkedin.com/in/jane-example",
            confidence="high",
            notes="Pass 2 confirmed title on the company team page",
        )


@pytest.mark.asyncio
async def test_two_pass_fills_partial_rows_and_writes_provenance(tmp_path: Path) -> None:
    xlsx_bytes = build_xlsx_bytes(
        headers=[
            "Candidate",
            "JobAdder employer",
            "JobAdder LinkedIn",
            "Location found",
            "Job title found",
            "Employer found",
        ],
        rows=[
            [
                "Jane Example",
                "SunGrid LLC",
                "https://www.linkedin.com/in/jane-example/detail/contact-info/",
                None,
                None,
                None,
            ]
        ],
        sheet_name="US",
    )
    manager = JobManager(
        jobs_root=tmp_path / "jobs",
        fetcher_factory=lambda _s: _FakeFetcher({}),  # type: ignore[arg-type]
        provider_factory=lambda _pid, key, model, _t: _TwoPassProvider(api_key=key, model=model),
    )
    upload = manager.create_job_from_upload("twopass.xlsx", xlsx_bytes)
    req = StartJobRequest(
        sheet_name="US",
        name_column="Candidate",
        url_column="JobAdder LinkedIn",
        context_columns=["JobAdder employer"],
        target_columns=TargetColumnMapping(
            name="__skip__",
            title="Job title found",
            company="Employer found",
            location="Location found",
        ),
        enrichment_mode="web_search",
        provider="openai",
        model="gpt-4o-mini",
        api_key=SecretStr("sk-two-pass"),
        enable_two_pass=True,
        batch_size=50,
    )
    await manager.start_job(upload.job_id, req)
    record = manager.get_job(upload.job_id)
    assert record is not None and record.task is not None
    await record.task

    snap = manager.get_snapshot(upload.job_id)
    assert snap is not None
    row = snap.rows[0]
    assert row.verification_status == "Verified"
    assert row.pass_resolved == "Pass 2"
    assert row.extracted_title == "Project Director"
    assert row.normalized_url == "https://www.linkedin.com/in/jane-example"
    assert record.jsonl_path.exists()
    assert snap.stats.pass2_resolved == 1

    wb = openpyxl.load_workbook(record.output_path)
    try:
        ws = wb["US"]
        headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
        col = {h: i + 1 for i, h in enumerate(headers)}
        assert ws.cell(row=2, column=col["Job title found"]).value == "Project Director"
        assert ws.cell(row=2, column=col["Pass Resolved"]).value == "Pass 2"
        assert ws.cell(row=2, column=col["Verification Status"]).value == "Verified"
    finally:
        wb.close()

