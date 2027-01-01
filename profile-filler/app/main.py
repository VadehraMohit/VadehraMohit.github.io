"""FastAPI application serving the local Profile Filler web UI and extraction API."""

from __future__ import annotations

import importlib.util
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import (
    MAX_UPLOAD_BYTES,
    SAMPLE_CANDIDATES_PATH,
    SAMPLE_FILE_PATH,
    STATIC_DIR,
    list_provider_specs,
)
from app.models import (
    JobSnapshot,
    ProviderInfo,
    ResumeJobRequest,
    StartJobRequest,
    UploadResponse,
)
from app.processor import JobManager


def _playwright_available() -> bool:
    return importlib.util.find_spec("playwright") is not None


def create_app(job_manager: Optional[JobManager] = None) -> FastAPI:
    manager = job_manager or JobManager()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await manager.shutdown()

    app = FastAPI(
        title="Profile Filler",
        description="Local, AI-agnostic profile extraction & public web-search enrichment tool for Excel workbooks.",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.job_manager = manager

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> FileResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            raise HTTPException(status_code=404, detail="UI assets not found.")
        return FileResponse(index_file, media_type="text/html")

    @app.get("/api/health")
    async def health() -> Dict[str, object]:
        return {
            "status": "ok",
            "version": __version__,
            "playwright_installed": _playwright_available(),
        }

    @app.get("/api/providers", response_model=List[ProviderInfo])
    async def list_providers() -> List[ProviderInfo]:
        return [
            ProviderInfo(
                id=spec.id,
                label=spec.label,
                description=spec.description,
                api_key_placeholder=spec.api_key_placeholder,
                docs_url=spec.docs_url,
                default_model=spec.default_model,
                models=list(spec.models),
                supports_custom_model=spec.supports_custom_model,
                supports_web_search=True,
            )
            for spec in list_provider_specs()
        ]

    @app.get("/api/sample")
    async def download_sample() -> FileResponse:
        if not SAMPLE_FILE_PATH.exists():
            raise HTTPException(status_code=404, detail="Sample workbook not found.")
        return FileResponse(
            SAMPLE_FILE_PATH,
            filename="sample_profiles.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    @app.post("/api/upload", response_model=UploadResponse)
    async def upload_workbook(
        request: Request, file: UploadFile = File(...)
    ) -> UploadResponse:
        mgr: JobManager = request.app.state.job_manager
        filename = file.filename or "upload.xlsx"
        if not filename.lower().endswith(".xlsx"):
            raise HTTPException(
                status_code=400,
                detail="Please upload an Excel workbook with the .xlsx extension.",
            )

        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds maximum size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
            )

        try:
            return mgr.create_job_from_upload(filename, content)
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail=f"Could not read Excel workbook: {exc}"
            ) from exc

    @app.get("/api/sample/candidates")
    async def download_candidate_sample() -> FileResponse:
        if not SAMPLE_CANDIDATES_PATH.exists():
            raise HTTPException(status_code=404, detail="Candidate sample workbook not found.")
        return FileResponse(
            SAMPLE_CANDIDATES_PATH,
            filename="sample_candidates.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    @app.post("/api/upload/sample", response_model=UploadResponse)
    async def upload_sample_workbook(request: Request) -> UploadResponse:
        mgr: JobManager = request.app.state.job_manager
        if not SAMPLE_FILE_PATH.exists():
            raise HTTPException(status_code=404, detail="Sample workbook not found.")
        return mgr.create_job_from_upload(
            SAMPLE_FILE_PATH.name, SAMPLE_FILE_PATH.read_bytes()
        )

    @app.post("/api/upload/sample-candidates", response_model=UploadResponse)
    async def upload_candidate_sample_workbook(request: Request) -> UploadResponse:
        mgr: JobManager = request.app.state.job_manager
        if not SAMPLE_CANDIDATES_PATH.exists():
            raise HTTPException(status_code=404, detail="Candidate sample workbook not found.")
        return mgr.create_job_from_upload(
            SAMPLE_CANDIDATES_PATH.name, SAMPLE_CANDIDATES_PATH.read_bytes()
        )

    @app.post("/api/jobs/{job_id}/start", response_model=JobSnapshot)
    async def start_job(
        job_id: str, payload: StartJobRequest, request: Request
    ) -> JobSnapshot:
        mgr: JobManager = request.app.state.job_manager
        try:
            return await mgr.start_job(job_id, payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/jobs/{job_id}/resume", response_model=JobSnapshot)
    async def resume_job(
        job_id: str, payload: ResumeJobRequest, request: Request
    ) -> JobSnapshot:
        mgr: JobManager = request.app.state.job_manager
        try:
            return await mgr.resume_job(job_id, payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/jobs/{job_id}", response_model=JobSnapshot)
    async def get_job_status(job_id: str, request: Request) -> JobSnapshot:
        mgr: JobManager = request.app.state.job_manager
        snapshot = mgr.get_snapshot(job_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
        return snapshot

    @app.get("/api/jobs/{job_id}/events")
    async def stream_job_events(job_id: str, request: Request) -> StreamingResponse:
        mgr: JobManager = request.app.state.job_manager
        if mgr.get_job(job_id) is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")

        return StreamingResponse(
            mgr.subscribe(job_id),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/jobs/{job_id}/cancel", response_model=JobSnapshot)
    async def cancel_job(job_id: str, request: Request) -> JobSnapshot:
        mgr: JobManager = request.app.state.job_manager
        try:
            return await mgr.cancel_job(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/jobs/{job_id}/download")
    async def download_results(job_id: str, request: Request) -> FileResponse:
        mgr: JobManager = request.app.state.job_manager
        record = mgr.get_job(job_id)
        if record is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
        if not record.output_path.exists():
            raise HTTPException(
                status_code=404,
                detail="No output workbook is available yet. Start the extraction job first.",
            )
        stem = Path(record.filename).stem
        out_name = f"{stem}_enriched.xlsx"
        return FileResponse(
            record.output_path,
            filename=out_name,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    return app


app = create_app()
