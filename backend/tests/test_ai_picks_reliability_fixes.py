"""Regression tests for the AI Picks final-answer and trace fixes."""

import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.ai_picks import AIPickTrace
from app.workers import ai_picks_worker as w
from app.workers import jobs as job_defs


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


@pytest.fixture(autouse=True)
def _isolate_job_progress(monkeypatch):
    monkeypatch.setattr("app.jobs.runner.report_progress", lambda *args, **kwargs: None)


def _patch_worker(monkeypatch, response_text: str):
    monkeypatch.setattr(w, "get_dynamic_models", AsyncMock(return_value=("hunter-m", "verifier-m")))
    monkeypatch.setattr(w, "get_configured_worker_reasoning_level", AsyncMock(return_value=None))
    monkeypatch.setattr(w, "_run_agent_loop_retry", AsyncMock(return_value=response_text))


def _patch_worker_sequence(monkeypatch, responses: list[str]) -> AsyncMock:
    monkeypatch.setattr(w, "get_dynamic_models", AsyncMock(return_value=("hunter-m", "verifier-m")))
    monkeypatch.setattr(w, "get_configured_worker_reasoning_level", AsyncMock(return_value=None))
    retry = AsyncMock(side_effect=responses)
    monkeypatch.setattr(w, "_run_agent_loop_retry", retry)
    return retry


async def test_hunter_parse_failure_saves_failed_trace(memory_db, monkeypatch):
    _patch_worker(monkeypatch, "I stopped before writing the JSON.")
    async with memory_db() as db:
        picks, error = await w._call_hunter(db, "market context")

    assert picks == []
    assert error is not None and "unparseable" in error
    async with memory_db() as db:
        trace = (await db.execute(select(AIPickTrace).where(AIPickTrace.agent_role == "HUNTER"))).scalar_one()
    assert trace.status == "FAILED"
    assert trace.error_message is not None
    assert trace.response == "I stopped before writing the JSON."


async def test_hunter_success_saves_success_trace(memory_db, monkeypatch):
    _patch_worker(monkeypatch, '<picks>[{"symbol": "INFY"}]</picks>')
    async with memory_db() as db:
        picks, error = await w._call_hunter(db, "market context")

    assert error is None
    assert picks == [{"symbol": "INFY"}]
    async with memory_db() as db:
        trace = (await db.execute(select(AIPickTrace).where(AIPickTrace.agent_role == "HUNTER"))).scalar_one()
    assert trace.status == "SUCCESS"
    assert trace.error_message is None


async def test_verifier_parse_failure_saves_failed_trace(memory_db, monkeypatch):
    _patch_worker(monkeypatch, "No JSON here.")
    async with memory_db() as db:
        picks, error = await w._call_verifier(db, [{"symbol": "INFY"}], "market context")

    assert picks == []
    assert error is not None and "unparseable" in error
    async with memory_db() as db:
        trace = (await db.execute(select(AIPickTrace).where(AIPickTrace.agent_role == "VERIFIER"))).scalar_one()
    assert trace.status == "FAILED"
    assert trace.error_message is not None


async def test_agent_loop_passes_validator_and_continuation_prompt(monkeypatch):
    captured = {}

    async def fake_stream(**kwargs):
        captured.update(kwargs)
        yield json.dumps({"type": "token", "text": "<picks>[]</picks>"})
        yield json.dumps({"type": "done"})

    monkeypatch.setattr(w, "stream_chat_completion", fake_stream)
    text = await w._run_agent_loop(
        [{"role": "user", "content": "scan"}],
        "hunter-m",
        required_tag="picks",
        expected_type=list,
    )

    assert text == "<picks>[]</picks>"
    validator = captured["response_validator"]
    assert validator("<picks>[]</picks>") is True
    assert validator("still thinking") is False
    assert "<picks>" in captured["continuation_prompt"]


async def test_final_answer_missing_is_not_retried(monkeypatch):
    calls = 0

    async def fake_loop(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise RuntimeError("AI provider error [FinalAnswerMissing]: no final answer")

    monkeypatch.setattr(w, "_run_agent_loop", fake_loop)
    with pytest.raises(RuntimeError):
        await w._run_agent_loop_retry(
            [{"role": "user", "content": "scan"}],
            "hunter-m",
            None,
            label="Hunter",
            attempts=3,
        )
    assert calls == 1


async def test_morning_wrapper_raises_on_error_outcome(monkeypatch):
    monkeypatch.setattr(
        "app.workers.ai_picks_worker.run_loop_1_and_2",
        AsyncMock(return_value="error:hunter parse failed"),
    )
    with pytest.raises(RuntimeError, match="hunter parse failed"):
        await job_defs._run_morning_job()


async def test_evening_wrapper_raises_on_false_outcome(monkeypatch):
    monkeypatch.setattr(
        "app.workers.ai_picks_worker.run_loop_3",
        AsyncMock(return_value=False),
    )
    with pytest.raises(RuntimeError, match="Evaluator run failed"):
        await job_defs._run_evening_job()


async def test_morning_wrapper_accepts_success_outcome(monkeypatch):
    monkeypatch.setattr(
        "app.workers.ai_picks_worker.run_loop_1_and_2",
        AsyncMock(return_value="ok"),
    )
    await job_defs._run_morning_job()


async def test_hunter_reask_recovers_with_one_success_trace(memory_db, monkeypatch):
    retry = _patch_worker_sequence(
        monkeypatch,
        [
            "I reviewed the market but stopped before writing the JSON.",
            '<picks>[{"symbol": "INFY"}, {"symbol": "TCS"}]</picks>',
        ],
    )
    async with memory_db() as db:
        picks, error = await w._call_hunter(db, "market context")

    assert error is None
    assert picks == [{"symbol": "INFY"}, {"symbol": "TCS"}]
    assert retry.await_count == 2
    async with memory_db() as db:
        traces = (
            await db.execute(select(AIPickTrace).where(AIPickTrace.agent_role == "HUNTER"))
        ).scalars().all()
    assert len(traces) == 1
    assert traces[0].status == "SUCCESS"
    assert traces[0].error_message is None


async def test_hunter_double_parse_failure_saves_one_failed_trace(memory_db, monkeypatch):
    _patch_worker_sequence(monkeypatch, ["prose only, no JSON", "still prose, no JSON"])
    async with memory_db() as db:
        picks, error = await w._call_hunter(db, "market context")

    assert picks == []
    assert error is not None and "unparseable" in error
    assert "attempt 1" in error and "attempt 2" in error
    async with memory_db() as db:
        traces = (
            await db.execute(select(AIPickTrace).where(AIPickTrace.agent_role == "HUNTER"))
        ).scalars().all()
    assert len(traces) == 1
    assert traces[0].status == "FAILED"
    assert "attempt 1" in traces[0].error_message
    assert "attempt 2" in traces[0].error_message


async def test_reask_message_names_tag_and_forbids_prose(memory_db, monkeypatch):
    retry = _patch_worker_sequence(monkeypatch, ["no JSON here", '<picks>[]</picks>'])
    async with memory_db() as db:
        await w._call_hunter(db, "market context")

    reask_messages = retry.await_args_list[1].kwargs["messages"]
    assert reask_messages[-2]["role"] == "assistant"
    user_message = reask_messages[-1]
    assert user_message["role"] == "user"
    assert "<picks>" in user_message["content"]
    assert "no prose" in user_message["content"].lower()
