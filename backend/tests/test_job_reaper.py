"""Startup reconciliation for interrupted jobs and executions."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.jobs import runner
from app.models.job import Job, JobExecution


@pytest.fixture
async def memory_db():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield session_maker
    await engine.dispose()


def _job(job_key: str, status: str, *, last_error: str | None = None) -> Job:
    return Job(
        job_key=job_key,
        name=job_key,
        description="",
        category="analytics",
        schedule_type="cron",
        status=status,
        progress_percent=50 if status == "running" else 0,
        last_error=last_error,
    )


def _execution(job_key: str, status: str, *, completed_at=None) -> JobExecution:
    return JobExecution(
        job_key=job_key,
        name=job_key,
        category="analytics",
        triggered_by="scheduled",
        status=status,
        started_at=datetime.now(timezone.utc),
        completed_at=completed_at,
        log_lines="[]",
    )


async def test_reaper_fails_only_stale_running_rows(memory_db, monkeypatch):
    monkeypatch.setattr(runner, "AsyncSessionLocal", memory_db)
    now = datetime.now(timezone.utc)

    async with memory_db() as db:
        db.add_all([
            _execution("job.ai_picks_morning", "running"),
            _execution("job.done", "completed", completed_at=now),
            _execution("job.failed", "failed", completed_at=now),
            _job("job.ai_picks_morning", "running"),
            _job("job.idle", "idle", last_error="old error"),
        ])
        await db.commit()

    counts = await runner.reap_interrupted_job_state()
    assert counts == {"executions": 1, "jobs": 1}

    async with memory_db() as db:
        executions = {
            row.job_key: row
            for row in (await db.execute(select(JobExecution))).scalars().all()
        }
        jobs = {
            row.job_key: row
            for row in (await db.execute(select(Job))).scalars().all()
        }

    stale = executions["job.ai_picks_morning"]
    assert stale.status == "failed"
    assert stale.completed_at is not None
    assert stale.error == "interrupted by app restart"
    assert "Interrupted by app restart" in stale.log_lines
    assert executions["job.done"].status == "completed"
    assert executions["job.failed"].status == "failed"

    assert jobs["job.ai_picks_morning"].status == "failed"
    assert jobs["job.ai_picks_morning"].progress_percent == 0
    assert jobs["job.ai_picks_morning"].last_error == "interrupted by app restart"
    assert jobs["job.idle"].status == "idle"
    assert jobs["job.idle"].last_error == "old error"


def test_waiting_preserves_last_error_and_idle_clears_it(monkeypatch):
    captured = []
    monkeypatch.setattr(runner, "_write_queue_enabled", lambda: False)
    monkeypatch.setattr(runner, "_execute_job_update", lambda key, values: captured.append((key, values)))

    runner.update_job_status_sync(
        "job.ai_picks_morning",
        "waiting",
        progress=100,
        message="Next run in 18.5h",
    )
    assert "last_error" not in captured[-1][1]

    runner.update_job_status_sync(
        "job.ai_picks_morning",
        "idle",
        progress=100,
        message="Completed",
    )
    assert captured[-1][1]["last_error"] is None
