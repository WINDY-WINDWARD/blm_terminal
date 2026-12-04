"""Final-answer validation and bounded continuation for the OpenAI agent loop."""

import json
from typing import Any

import pytest

from app.services import llm_provider as lp


def _summary(content: str) -> dict[str, Any]:
    return {
        "content": content,
        "reasoning": "",
        "finish_reason": "stop",
        "tool_calls_map": {},
        "usage": {},
    }


def _install_turns(monkeypatch, responses: list[str]) -> list[list[dict[str, Any]]]:
    calls: list[list[dict[str, Any]]] = []

    async def fake_turn(**kwargs):
        calls.append([dict(m) for m in kwargs["payload"]["messages"]])
        content = responses[min(len(calls) - 1, len(responses) - 1)]
        yield "event", json.dumps({"type": "token", "text": content})
        yield "done", _summary(content)

    def fake_extract(tool_calls_map, passthrough_thought_signature=False):
        return [], [], []

    monkeypatch.setattr(lp, "_get_shared_client", lambda: object())
    monkeypatch.setattr(lp, "_run_stream_turn", fake_turn)
    monkeypatch.setattr(lp, "_extract_normalised_tool_calls", fake_extract)
    return calls


async def _executor(_normalised):
    return [], []


async def _collect(
    monkeypatch,
    responses: list[str],
    *,
    validator=None,
    max_continuations: int = 2,
) -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]:
    calls = _install_turns(monkeypatch, responses)
    events: list[dict[str, Any]] = []
    async for raw in lp._run_openai_loop(
        messages=[{"role": "user", "content": "scan the market"}],
        model="gpt-6-luna",
        api_key="test-key",
        tools=[],
        tool_executor=_executor,
        max_iter=10,
        base_url="http://127.0.0.1:8317/v1",
        response_validator=validator,
        continuation_prompt="Continue and finish now.",
        max_continuations=max_continuations,
    ):
        events.append(json.loads(raw))
    return events, calls


def _picks_validator(text: str) -> bool:
    return "<picks>" in text and "</picks>" in text


async def test_invalid_final_turn_is_nudged_then_accepted(monkeypatch):
    events, calls = await _collect(
        monkeypatch,
        ["Let me verify the finalists.", "<picks>[{\"symbol\": \"INFY\"}]</picks>"],
        validator=_picks_validator,
    )

    assert len(calls) == 2
    assert calls[1][-1] == {"role": "user", "content": "Continue and finish now."}
    assert calls[1][1] == {"role": "assistant", "content": "Let me verify the finalists."}
    assert events[-1] == {"type": "done"}
    assert not any(event["type"] == "error" for event in events)
    assert [event["type"] for event in events] == ["token", "token", "done"]
    assert "INFY" in events[1]["text"]


async def test_missing_final_answer_after_bounded_continuations_fails(monkeypatch):
    events, calls = await _collect(
        monkeypatch,
        ["Still checking.", "Still checking again.", "One more look."],
        validator=_picks_validator,
    )

    assert len(calls) == 3, "initial turn plus two continuations"
    assert events[-2]["type"] == "error"
    assert events[-2]["error_class"] == "FinalAnswerMissing"
    assert events[-1] == {"type": "done"}


async def test_continuation_budget_cannot_exceed_three(monkeypatch):
    events, calls = await _collect(
        monkeypatch,
        ["Still checking."],
        validator=_picks_validator,
        max_continuations=99,
    )

    assert len(calls) == 4, "initial turn plus the capped three continuations"
    assert events[-2]["error_class"] == "FinalAnswerMissing"
    assert "3 continuation attempt(s)" in events[-2]["message"]


async def test_earlier_json_draft_does_not_satisfy_final_turn(monkeypatch):
    calls: list[list[dict[str, Any]]] = []
    responses = [
        '<picks>[{"symbol": "OLD"}]</picks>',
        "Done checking.",
        '<picks>[{"symbol": "NEW"}]</picks>',
    ]

    async def fake_turn(**kwargs):
        calls.append([dict(m) for m in kwargs["payload"]["messages"]])
        content = responses[min(len(calls) - 1, len(responses) - 1)]
        yield "event", json.dumps({"type": "token", "text": content})
        yield "done", _summary(content)

    def fake_extract(tool_calls_map, passthrough_thought_signature=False):
        if len(calls) == 1:
            return [], [{"id": "call-1", "name": "noop", "args": {}}], []
        return [], [], []

    monkeypatch.setattr(lp, "_get_shared_client", lambda: object())
    monkeypatch.setattr(lp, "_run_stream_turn", fake_turn)
    monkeypatch.setattr(lp, "_extract_normalised_tool_calls", fake_extract)

    events: list[dict[str, Any]] = []
    async for raw in lp._run_openai_loop(
        messages=[{"role": "user", "content": "scan the market"}],
        model="gpt-6-luna",
        api_key="test-key",
        tools=[],
        tool_executor=_executor,
        max_iter=10,
        base_url="http://127.0.0.1:8317/v1",
        response_validator=_picks_validator,
        continuation_prompt="Continue and finish now.",
    ):
        events.append(json.loads(raw))

    assert len(calls) == 3, "the earlier draft must not suppress the nudge"
    assert calls[2][-1] == {"role": "user", "content": "Continue and finish now."}
    assert events[-1] == {"type": "done"}
    assert not any(event["type"] == "error" for event in events)
    assert "NEW" in events[-2]["text"]


async def test_no_validator_preserves_single_turn_behavior(monkeypatch):
    events, calls = await _collect(monkeypatch, ["Plain answer."])

    assert len(calls) == 1
    assert calls[0] == [{"role": "user", "content": "scan the market"}]
    assert events == [
        {"type": "token", "text": "Plain answer."},
        {"type": "done"},
    ]
