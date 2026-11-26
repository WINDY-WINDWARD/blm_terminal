"""Tests for reasoning-level capability resolution."""

import pytest

from app.services import model_capabilities as caps


def test_order_levels_keeps_canonical_order_and_drops_unknown():
    assert caps.order_levels(["max", "low", "bogus", "medium"]) == ["low", "medium", "max"]
    assert caps.order_levels(None) == []


def test_levels_from_thinking_prefers_named_levels():
    thinking = {"levels": ["high", "low"], "min": 1024, "max": 64000}
    assert caps._levels_from_thinking(thinking) == ["low", "high"]


def test_levels_from_thinking_derives_from_budget_range():
    # Claude budget-only models start at 1024 tokens.
    thinking = {"min": 1024, "max": 128000, "zero_allowed": True}
    assert caps._levels_from_thinking(thinking) == [
        "none",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    ]


def test_levels_from_thinking_clamps_upper_budget():
    # gemini-2.5-flash caps thinking at 24576 tokens.
    thinking = {"min": 128, "max": 24576}
    assert caps._levels_from_thinking(thinking) == ["minimal", "low", "medium", "high"]


def test_lookup_strips_tier_suffix():
    table = {"gemini-3.8-flash": ["low", "medium", "high"]}
    assert caps._lookup(table, "gemini-3.8-flash-high") == ["low", "medium", "high"]
    assert caps._lookup(table, "missing-model") is None


def test_curated_levels_match_prefixes():
    assert caps.curated_levels("groq", "openai/gpt-oss-120b") == ["low", "medium", "high"]
    # Toggle-only models expose no graded levels.
    assert caps.curated_levels("xai", "grok-4.20-non-reasoning") == []
    assert caps.curated_levels("unknown", "whatever") == []


@pytest.mark.asyncio
async def test_resolve_medium_falls_back_to_high_when_unsupported(monkeypatch):
    async def levels(route_id, model):
        return ["low", "high"]

    monkeypatch.setattr(caps, "get_model_levels", levels)
    assert await caps.resolve_effective_level("oauth:kimi", "kimi-k2.6", "medium") == "high"


@pytest.mark.asyncio
async def test_resolve_keeps_medium_when_supported(monkeypatch):
    async def levels(route_id, model):
        return ["low", "medium", "high"]

    monkeypatch.setattr(caps, "get_model_levels", levels)
    assert await caps.resolve_effective_level("oauth:antigravity", "gemini-3.8-flash", "medium") == "medium"


@pytest.mark.asyncio
async def test_resolve_unknown_model_omits_parameter(monkeypatch):
    async def levels(route_id, model):
        return []

    monkeypatch.setattr(caps, "get_model_levels", levels)
    assert await caps.resolve_effective_level("endpoint:custom", "mystery-model", "medium") is None


@pytest.mark.asyncio
async def test_resolve_default_omits_parameter(monkeypatch):
    async def levels(route_id, model):
        return ["low", "medium", "high"]

    monkeypatch.setattr(caps, "get_model_levels", levels)
    assert await caps.resolve_effective_level("oauth:antigravity", "gemini-3.8-flash", "default") is None


@pytest.mark.asyncio
async def test_resolve_gpt6_with_tools_omits_parameter(monkeypatch):
    async def levels(route_id, model):
        return ["low", "medium", "high", "xhigh", "max"]

    monkeypatch.setattr(caps, "get_model_levels", levels)
    assert (
        await caps.resolve_effective_level(
            "direct:openai", "gpt-6.2-astra", "high", has_tools=True
        )
        is None
    )


@pytest.mark.asyncio
async def test_resolve_unsupported_requested_level_falls_back(monkeypatch):
    async def levels(route_id, model):
        return ["low", "high", "max"]

    monkeypatch.setattr(caps, "get_model_levels", levels)
    # "minimal" is not offered, and medium is not either, so high wins.
    assert await caps.resolve_effective_level("oauth:kimi", "kimi-k3", "minimal") == "high"


def test_build_turn_payload_sets_reasoning_effort():
    from app.services.llm_provider import _build_turn_payload

    payload = _build_turn_payload("blm:route/model", [], [], None, "high")
    assert payload["reasoning_effort"] == "high"

    plain = _build_turn_payload("blm:route/model", [], [], None)
    assert "reasoning_effort" not in plain


@pytest.mark.asyncio
async def test_worker_agent_loop_forwards_reasoning_level(monkeypatch):
    from app.workers import ai_picks_worker

    seen: dict[str, object] = {}

    async def fake_stream(*args, **kwargs):
        seen.update(kwargs)
        yield '{"type": "token", "text": "ok"}'

    monkeypatch.setattr(ai_picks_worker, "stream_chat_completion", fake_stream)
    result = await ai_picks_worker._run_agent_loop(
        messages=[{"role": "user", "content": "scan"}],
        model="blm:route/model",
        reasoning_level="high",
    )
    assert result == "ok"
    assert seen["reasoning_level"] == "high"
