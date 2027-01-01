"""End-to-end API tests covering upload, web search, pilot + resume, SSE, cancel, and download."""

from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
from typing import Dict, Optional

import httpx
import openpyxl
import pytest

from app.main import create_app
from app.models import ExtractedProfile, FetchOutcome, FetchResult
from app.processor import JobManager
from app.providers.base import AIProvider
from tests.conftest import build_xlsx_bytes


class _MockFetcher:
    def __init__(self, delay_sec: float = 0.0) -> None:
        self._delay_sec = delay_sec

    async def aclose(self) -> None:
        return None

    async def fetch(self, raw_url: str) -> FetchResult:
        if self._delay_sec:
            await asyncio.sleep(self._delay_sec)
        if "blocked" in raw_url:
            return FetchResult(
                outcome=FetchOutcome.BLOCKED,
                url=raw_url,
                status_code=403,
                reason="Access forbidden (HTTP 403)",
                fetch_method="httpx",
            )
        return FetchResult(
            outcome=FetchOutcome.OK,
            url=raw_url,
            status_code=200,
            extracted_text=f"Public profile page for {raw_url}",
            fetch_method="httpx",
        )


class _MockProvider(AIProvider):
    provider_id = "gemini"

    async def extract_profile(
        self,
        *,
        input_name: str,
        url: str,
        page_text: str,
        context_hints: Optional[Dict[str, str]] = None,
    ) -> ExtractedProfile:
        return ExtractedProfile(
            name=input_name,
            title="Director of Engineering",
            company="Horizon AI",
            location="Melbourne, AU",
            source_url=url,
            confidence="high",
            notes="Verified on public bio",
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
        missing_fields: Optional[list] = None,
    ) -> ExtractedProfile:
        company = (context_hints or {}).get("JobAdder employer") or "Pacific Wind Energy"
        return ExtractedProfile(
            name=input_name,
            title="VP Offshore Wind",
            company=company,
            location="San Francisco, CA",
            source_url="https://pacificwind.example/leadership",
            confidence="high",
            notes="Verified via public web search",
        )


@pytest.mark.asyncio
async def test_health_providers_and_ui_endpoints(tmp_path: Path) -> None:
    manager = JobManager(jobs_root=tmp_path / "jobs")
    app = create_app(job_manager=manager)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        root = await client.get("/")
        assert root.status_code == 200
        assert "Profile Filler" in root.text

        health = await client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        providers = await client.get("/api/providers")
        assert providers.status_code == 200
        body = providers.json()
        assert [p["id"] for p in body] == ["openai", "grok", "gemini", "openrouter"]
        assert all(p["supports_web_search"] is True for p in body)

        sample = await client.get("/api/sample")
        assert sample.status_code == 200
        assert len(sample.content) > 1000

        sample_up = await client.post("/api/upload/sample")
        assert sample_up.status_code == 200
        sample_payload = sample_up.json()
        assert sample_payload["filename"] == "sample_profiles.xlsx"
        assert sample_payload["sheets"][0]["detected_name_column"] == "Full Name"
        assert sample_payload["sheets"][0]["detected_url_column"] == "Profile URL"

        candidates = await client.get("/api/sample/candidates")
        assert candidates.status_code == 200
        assert len(candidates.content) > 1000

        cand_up = await client.post("/api/upload/sample-candidates")
        assert cand_up.status_code == 200
        cand_payload = cand_up.json()
        assert cand_payload["filename"] == "sample_candidates.xlsx"
        sheet = cand_payload["sheets"][0]
        assert sheet["detected_name_column"] == "Candidate"
        assert sheet["detected_url_column"] == "JobAdder LinkedIn"
        assert sheet["detected_target_columns"]["location"] == "Location found"
        assert sheet["detected_target_columns"]["title"] == "Job title found"
        assert sheet["detected_target_columns"]["company"] == "Employer found"
        assert sheet["url_hygiene"]["total_rows"] == 4
        assert sheet["url_hygiene"]["changed_count"] >= 2
        assert sheet["url_hygiene"]["url_type_counts"]["public_in"] >= 1
        assert sheet["url_hygiene"]["url_type_counts"]["enterprise_recruiter"] == 1
        assert "v3" in root.text


@pytest.mark.asyncio
async def test_upload_rejects_non_xlsx(tmp_path: Path) -> None:
    manager = JobManager(jobs_root=tmp_path / "jobs")
    app = create_app(job_manager=manager)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.post(
            "/api/upload",
            files={"file": ("contacts.csv", b"name,url\nA,https://a.com\n", "text/csv")},
        )
        assert resp.status_code == 400


@pytest.mark.asyncio
async def test_full_upload_start_sse_and_download_flow(tmp_path: Path) -> None:
    manager = JobManager(
        jobs_root=tmp_path / "jobs",
        fetcher_factory=lambda _s: _MockFetcher(delay_sec=0.02),  # type: ignore[arg-type]
        provider_factory=lambda _pid, key, model, _t: _MockProvider(api_key=key, model=model),
    )
    app = create_app(job_manager=manager)
    secret_key = "AIza-api-test-secret"

    xlsx_bytes = build_xlsx_bytes(
        headers=["Full Name", "Profile URL"],
        rows=[
            ["Priya Nair", "https://example.org/priya"],
            ["Blocked User", "https://example.org/blocked"],
        ],
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        up = await client.post(
            "/api/upload",
            files={
                "file": (
                    "leads.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert up.status_code == 200
        up_data = up.json()
        job_id = up_data["job_id"]

        start = await client.post(
            f"/api/jobs/{job_id}/start",
            json={
                "sheet_name": up_data["default_sheet"],
                "name_column": "Full Name",
                "url_column": "Profile URL",
                "enrichment_mode": "direct_fetch",
                "provider": "gemini",
                "model": "gemini-2.5-flash",
                "api_key": secret_key,
                "delay_min_sec": 0.0,
                "delay_max_sec": 0.0,
            },
        )
        assert start.status_code == 200
        assert secret_key not in start.text

        sse_events: list[str] = []
        async with client.stream("GET", f"/api/jobs/{job_id}/events") as stream:
            assert stream.status_code == 200
            async for line in stream.aiter_lines():
                if line.startswith("event:"):
                    ev_name = line.split(":", 1)[1].strip()
                    sse_events.append(ev_name)
                    if ev_name == "done":
                        break

        assert "snapshot" in sse_events
        assert "done" in sse_events

        status_resp = await client.get(f"/api/jobs/{job_id}")
        assert status_resp.status_code == 200
        assert secret_key not in status_resp.text
        snap = status_resp.json()
        assert snap["status"] == "completed"
        assert snap["stats"]["succeeded"] == 1
        assert snap["stats"]["blocked"] == 1

        dl = await client.get(f"/api/jobs/{job_id}/download")
        assert dl.status_code == 200
        assert "leads_enriched.xlsx" in dl.headers.get("content-disposition", "")

        wb = openpyxl.load_workbook(BytesIO(dl.content))
        try:
            ws = wb["Contacts"]
            headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
            col = {h: i + 1 for i, h in enumerate(headers)}
            assert ws.cell(row=2, column=col["Extracted Name"]).value == "Priya Nair"
            assert ws.cell(row=2, column=col["Extracted Title"]).value == "Director of Engineering"
            assert ws.cell(row=2, column=col["Extracted Company"]).value == "Horizon AI"
            assert ws.cell(row=2, column=col["Extracted Location"]).value == "Melbourne, AU"
            assert ws.cell(row=2, column=col["Source URL"]).value == "https://example.org/priya"
            assert ws.cell(row=3, column=col["Extraction Status"]).value == "blocked"
        finally:
            wb.close()


@pytest.mark.asyncio
async def test_pilot_batch_then_resume_endpoint_with_target_mapping(tmp_path: Path) -> None:
    manager = JobManager(
        jobs_root=tmp_path / "jobs",
        fetcher_factory=lambda _s: _MockFetcher(),  # type: ignore[arg-type]
        provider_factory=lambda _pid, key, model, _t: _MockProvider(api_key=key, model=model),
    )
    app = create_app(job_manager=manager)

    xlsx_bytes = build_xlsx_bytes(
        headers=[
            "Candidate",
            "JobAdder employer",
            "Location found",
            "Job title found",
            "Employer found",
            "JobAdder LinkedIn",
        ],
        rows=[
            [
                "Candidate A",
                "Old Wind Co",
                None,
                None,
                None,
                "https://www.linkedin.com/in/candidate-a",
            ],
            [
                "Candidate B",
                "Old Solar Co",
                None,
                None,
                None,
                "https://www.linkedin.com/recruiter/profile/555,PTS,PTS",
            ],
        ],
        sheet_name="US",
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        up = await client.post(
            "/api/upload",
            files={"file": ("candidates.xlsx", xlsx_bytes, "application/octet-stream")},
        )
        assert up.status_code == 200
        up_data = up.json()
        job_id = up_data["job_id"]
        sheet = up_data["sheets"][0]
        assert sheet["recommended_enrichment_mode"] == "web_search"
        assert sheet["detected_target_columns"]["location"] == "Location found"

        # Pilot run: max_rows=1
        start = await client.post(
            f"/api/jobs/{job_id}/start",
            json={
                "sheet_name": "US",
                "name_column": "Candidate",
                "url_column": "JobAdder LinkedIn",
                "context_columns": ["JobAdder employer"],
                "target_columns": {
                    "name": "__skip__",
                    "title": "Job title found",
                    "company": "Employer found",
                    "location": "Location found",
                },
                "enrichment_mode": "web_search",
                "provider": "gemini",
                "model": "gemini-2.5-flash",
                "api_key": "AIza-pilot",
                "max_rows": 1,
                "delay_min_sec": 0.0,
                "delay_max_sec": 0.0,
            },
        )
        assert start.status_code == 200

        async with client.stream("GET", f"/api/jobs/{job_id}/events") as stream:
            async for line in stream.aiter_lines():
                if line.startswith("event:") and line.split(":", 1)[1].strip() == "done":
                    break

        mid = (await client.get(f"/api/jobs/{job_id}")).json()
        assert mid["stats"]["succeeded"] == 1
        assert mid["stats"]["pending"] == 1
        assert mid["can_resume"] is True

        # Resume remaining pending row via /resume
        res = await client.post(
            f"/api/jobs/{job_id}/resume",
            json={"api_key": "AIza-resume"},
        )
        assert res.status_code == 200
        assert "AIza-resume" not in res.text

        async with client.stream("GET", f"/api/jobs/{job_id}/events") as stream:
            async for line in stream.aiter_lines():
                if line.startswith("event:") and line.split(":", 1)[1].strip() == "done":
                    break

        done = (await client.get(f"/api/jobs/{job_id}")).json()
        assert done["stats"]["succeeded"] == 2
        assert done["stats"]["pending"] == 0
        assert done["can_resume"] is False

        dl = await client.get(f"/api/jobs/{job_id}/download")
        wb = openpyxl.load_workbook(BytesIO(dl.content))
        try:
            ws = wb["US"]
            assert ws.cell(row=2, column=3).value == "San Francisco, CA"
            assert ws.cell(row=2, column=4).value == "VP Offshore Wind"
            assert ws.cell(row=2, column=5).value == "Old Wind Co"
            assert ws.cell(row=3, column=3).value == "San Francisco, CA"
        finally:
            wb.close()


@pytest.mark.asyncio
async def test_cancel_endpoint_returns_cancelled_and_downloadable_partial(tmp_path: Path) -> None:
    manager = JobManager(
        jobs_root=tmp_path / "jobs",
        fetcher_factory=lambda _s: _MockFetcher(delay_sec=0.15),  # type: ignore[arg-type]
        provider_factory=lambda _pid, key, model, _t: _MockProvider(api_key=key, model=model),
    )
    app = create_app(job_manager=manager)

    xlsx_bytes = build_xlsx_bytes(
        headers=["Full Name", "Profile URL"],
        rows=[[f"User {i}", f"https://example.org/u{i}"] for i in range(5)],
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        up = await client.post(
            "/api/upload",
            files={"file": ("cancel.xlsx", xlsx_bytes, "application/octet-stream")},
        )
        job_id = up.json()["job_id"]

        await client.post(
            f"/api/jobs/{job_id}/start",
            json={
                "sheet_name": "Contacts",
                "name_column": "Full Name",
                "url_column": "Profile URL",
                "enrichment_mode": "direct_fetch",
                "provider": "gemini",
                "model": "gemini-2.5-flash",
                "api_key": "AIza-cancel-key",
                "delay_min_sec": 0.0,
                "delay_max_sec": 0.0,
            },
        )
        await asyncio.sleep(0.05)

        cancel = await client.post(f"/api/jobs/{job_id}/cancel")
        assert cancel.status_code == 200
        assert cancel.json()["status"] == "cancelled"
        assert cancel.json()["can_resume"] is True

        dl = await client.get(f"/api/jobs/{job_id}/download")
        assert dl.status_code == 200
        assert len(dl.content) > 1000
