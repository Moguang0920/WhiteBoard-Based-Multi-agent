"""Local review console: a tiny FastAPI surface over ``run_review``.

Design constraints:
- local tool, so bind 127.0.0.1 by default and keep state in memory
- one review at a time (a Board owns one run; concurrent runs fight for quota)
- never echo credentials: ``/api/config`` only reports whether a key is set
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ..apps.codereview import run_review
from ..llm_settings import resolve_settings

STATIC_DIR = Path(__file__).parent / "static"
REPORTS_DIR = ".bb/reports"
MAX_JOBS = 50

app = FastAPI(title="bb review console", docs_url=None, redoc_url=None)


class ReviewIn(BaseModel):
    repo: str = "."
    base: str = "HEAD~1"
    head: str | None = "HEAD"
    worktree: bool = False
    timeout: float | None = Field(default=300.0, ge=10, le=3600)


@dataclass
class Job:
    id: str
    repo: str
    base: str
    head: str
    status: str = "running"
    started: float = field(default_factory=time.time)
    finished: float | None = None
    error: str | None = None
    run: dict[str, Any] | None = None
    review: dict[str, Any] | None = None
    agents: dict[str, Any] = field(default_factory=dict)
    report_path: str | None = None
    markdown: str | None = None


JOBS: dict[str, Job] = {}


def _trim_jobs() -> None:
    if len(JOBS) <= MAX_JOBS:
        return
    excess = len(JOBS) - MAX_JOBS
    for job_id in sorted(JOBS, key=lambda k: JOBS[k].started)[:excess]:
        if JOBS[job_id].status != "running":
            JOBS.pop(job_id, None)


async def _execute(job: Job, head: str) -> None:
    try:
        outcome = await run_review(
            job.repo,
            job.base,
            head,
            reports_dir=REPORTS_DIR,
            timeout=300.0,
        )
        report = outcome.report
        job.run = {
            "run_id": report.run_id,
            "status": report.status,
            "steps": report.steps,
            "artifacts": report.artifacts,
            "tokens": report.tokens,
            "cost_usd": report.cost_usd,
            "duration_s": report.duration_s,
            "tool_calls": report.tool_calls,
            "failures": [asdict(f) for f in report.failures],
            "reason": report.reason,
        }
        job.agents = {
            name: {
                "executions": stats.executions,
                "failures": stats.failures,
                "tokens": stats.total_tokens,
                "tool_calls": stats.tool_calls,
            }
            for name, stats in report.agents.items()
        }
        review = outcome.review
        if review is not None:
            job.review = {
                "verdict": review.verdict,
                "summary": review.summary,
                "stats": review.stats,
                "findings": [finding.model_dump() for finding in review.findings],
            }
        if outcome.written:
            job.report_path = outcome.written[-1].path
            try:
                job.markdown = Path(job.report_path).read_text(encoding="utf-8")
            except OSError:
                job.markdown = None
        job.status = "done" if review is not None else "failed"
        if review is None:
            job.error = "no ReviewReport was produced; check agent failures"
    except Exception as exc:  # noqa: BLE001 - surfaced to the UI
        job.status = "failed"
        job.error = f"{type(exc).__name__}: {exc}"
    finally:
        job.finished = time.time()


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"ok": True}


@app.get("/api/config")
async def config() -> dict[str, Any]:
    settings = resolve_settings()
    return {
        "model": settings.model,
        "provider": settings.provider,
        "api_base": settings.api_base,
        "has_key": bool(settings.api_key),
    }


@app.post("/api/review")
async def create_review(body: ReviewIn) -> dict[str, Any]:
    repo = Path(body.repo).expanduser()
    if not repo.exists():
        raise HTTPException(status_code=400, detail=f"repo not found: {body.repo}")
    if any(job.status == "running" for job in JOBS.values()):
        raise HTTPException(status_code=409, detail="another review is already running")

    head = "" if body.worktree else (body.head or "HEAD")
    job = Job(
        id=uuid.uuid4().hex[:12],
        repo=str(repo.resolve()),
        base=body.base,
        head=head or "(worktree)",
    )
    JOBS[job.id] = job
    _trim_jobs()
    asyncio.create_task(_execute(job, head))
    return {"job_id": job.id}


@app.get("/api/review/{job_id}")
async def get_review(job_id: str) -> dict[str, Any]:
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="unknown job")
    elapsed = (job.finished or time.time()) - job.started
    running = job.status == "running"
    return {
        "job_id": job.id,
        "status": job.status,
        "repo": job.repo,
        "base": job.base,
        "head": job.head,
        "elapsed_s": round(elapsed, 1),
        "error": job.error,
        "run": job.run,
        "review": job.review,
        "agents": job.agents,
        "report_path": job.report_path,
        # only ship the markdown once the job settles
        "markdown": None if running else job.markdown,
    }
