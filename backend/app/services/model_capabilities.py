"""Per-model reasoning-level capabilities.

CLIProxyAPI passes ``reasoning_effort`` through to the upstream provider. Some
providers reject a level that the model does not support, so the app must know
which levels each model accepts before it sends a request.

Sources, in order:

1. CLIProxyAPI static model definitions (OAuth routes and the ``aistudio`` /
   ``claude`` direct routes). The proxy embeds this metadata, so no extra
   credential is needed.
2. The OpenCode Zen and Go gateway model lists, which expose
   ``capabilities.reasoning.effort``.
3. The DeepSeek model list, which exposes ``effort.supported_levels``.
4. The public OpenRouter catalog, which exposes ``reasoning.supported_efforts``.
5. A curated table for providers that document effort levels but do not expose
   them through an API (OpenAI, xAI, Groq, NVIDIA, Together).

A model with no metadata shows only ``Default`` in the UI. The app then omits
``reasoning_effort`` and the provider applies its own default.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

import httpx

logger = logging.getLogger(__name__)

CANONICAL_LEVELS: tuple[str, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
DEFAULT_LEVEL = "medium"

# Named level to token budget, from CLIProxyAPI internal/thinking/convert.go.
# Only used to derive levels for models that declare a budget range but no
# named levels (the Claude and older Gemini catalogs).
_BUDGET_ORDER: tuple[tuple[str, int], ...] = (
    ("minimal", 512),
    ("low", 1024),
    ("medium", 8192),
    ("high", 24576),
    ("xhigh", 32768),
    ("max", 128000),
)

_GATEWAY_URLS: dict[str, str] = {
    "direct:zen-paid": "https://opencode.ai/zen/v1/models",
    "direct:go": "https://opencode.ai/zen/go/v1/models",
}
_OPENROUTER_URL = "https://openrouter.ai/api/v1/models"
_DEEPSEEK_URL = "https://api.deepseek.com/models"

_CACHE_TTL = 600.0
_FETCH_TIMEOUT = 4.0
_cache: dict[str, tuple[float, Any]] = {}


# ---------------------------------------------------------------------------
# Curated provider table
# ---------------------------------------------------------------------------

# Provider -> ordered (model prefix, levels). The first matching prefix wins, so
# specific families must come before general ones. An empty tuple means the
# model accepts no graded effort (Default only).
CURATED_LEVELS: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "openai": (
        ("gpt-6.2", ("low", "medium", "high", "xhigh", "max")),
        ("gpt-6.1", ("low", "medium", "high", "xhigh", "max")),
        ("gpt-6", ("low", "medium", "high", "xhigh", "max")),
        ("gpt-5.6", ("none", "low", "medium", "high", "xhigh", "max")),
        ("gpt-5.5", ("low", "medium", "high", "xhigh", "max")),
        ("gpt-5", ("minimal", "low", "medium", "high")),
        ("o4-mini", ("low", "medium", "high")),
        ("o3-mini", ("low", "medium", "high")),
        ("o3", ("low", "medium", "high")),
    ),
    "xai": (
        ("grok-4.7", ("low", "medium", "high", "xhigh")),
        ("grok-4.6", ("low", "medium", "high", "xhigh")),
        ("grok-4.5", ("low", "medium", "high")),
        ("grok-4.20-non-reasoning", ()),
        ("grok-4.20", ("low", "medium", "high", "xhigh")),
        ("grok-4", ("low", "medium", "high")),
        ("grok-3-mini", ("low", "medium", "high")),
    ),
    "groq": (
        ("openai/gpt-oss", ("low", "medium", "high")),
        ("gpt-oss", ("low", "medium", "high")),
        ("qwen3.8-27b", ("none", "low", "medium", "high")),
        ("muse-spark-open", ("low", "medium", "high", "xhigh")),
    ),
    "deepseek": (
        ("deepseek-v4", ("low", "high", "max")),
        ("deepseek-chat", ("low", "high", "max")),
        ("deepseek-reasoner", ("low", "high", "max")),
    ),
    "nvidia": (
        ("deepseek-ai/deepseek-r1", ("low", "medium", "high")),
    ),
    "zen-paid": (
        ("gpt-6", ("low", "medium", "high", "xhigh", "max")),
        ("gpt-5.6", ("none", "low", "medium", "high", "xhigh", "max")),
        ("gpt-5", ("minimal", "low", "medium", "high")),
        ("claude-opus-4-8", ("low", "medium", "high", "xhigh", "max")),
        ("claude-opus-5", ("low", "medium", "high", "xhigh", "max")),
        ("claude-sonnet-5", ("low", "medium", "high", "xhigh", "max")),
        ("claude-opus-4", ("low", "medium", "high", "max")),
        ("claude-sonnet-4", ("low", "medium", "high", "max")),
        ("claude-haiku-4-5", ()),
        ("claude-sonnet-4-5", ()),
        ("gemini-3.8-flash", ("low", "medium", "high")),
        ("gemini-4-argon", ("low", "medium", "high")),
        ("gemini-3.5-flash", ("minimal", "low", "medium", "high")),
        ("gemini-3.6-flash", ("minimal", "low", "medium", "high")),
        ("gemini-3.7-flash", ("minimal", "low", "medium", "high")),
        ("kimi-k3.1-pro", ("low", "high", "max")),
        ("kimi-k3", ("max",)),
        ("kimi-k2.7-code", ("low", "high")),
        ("minimax-m2.5", ()),
        ("minimax-m3", ()),
        ("minimax", ("low", "medium", "high", "xhigh", "max")),
        ("glm-5.3", ("low", "high", "max")),
        ("deepseek-v4-pro", ("high", "max")),
        ("deepseek-v4", ("low", "high", "max")),
        ("grok-4.7", ("low", "medium", "high", "xhigh")),
        ("grok-4.6", ("low", "medium", "high", "xhigh")),
        ("grok-4.5", ("low", "medium", "high")),
        ("muse-spark-1.3", ("minimal", "low", "medium", "high", "xhigh", "max")),
        ("muse-spark-1.2", ("minimal", "low", "medium", "high", "xhigh")),
        ("muse-wonder", ("minimal", "low", "medium", "high", "xhigh", "max")),
        ("qwen3.8", ("low", "high", "max")),
        ("qwen3.5-plus", ()),
        ("big-pickle", ()),
    ),
    "go": (
        ("deepseek-v4.1-flash", ("low", "high", "max")),
        ("deepseek-v4", ("high", "max")),
        ("kimi-k3.1-pro", ("low", "high", "max")),
        ("kimi-k3", ("max",)),
        ("kimi-k2.7-code", ("low", "high")),
        ("gemini-4-argon", ("low", "medium", "high")),
        ("minimax-m3.1-flash", ("low", "medium", "high", "xhigh", "max")),
        ("minimax-m3", ()),
        ("minimax", ("low", "medium", "high")),
        ("glm-5.3-flash", ("low", "high")),
        ("glm-5.3", ("low", "high", "max")),
        ("gpt-6", ("low", "medium", "high", "xhigh", "max")),
        ("gpt-5.6", ("none", "low", "medium", "high", "xhigh", "max")),
        ("grok-4.7", ("low", "medium", "high", "xhigh")),
        ("muse-spark-1.3", ("minimal", "low", "medium", "high", "xhigh", "max")),
        ("qwen3.8", ("low", "high", "max")),
        ("qwen3.7-plus", ()),
        ("mimo-v2.6", ()),
        ("longcat", ()),
        ("hungerg", ()),
        ("hy4", ()),
        ("hy3", ()),
        ("step-5", ()),
        ("beam-free", ()),
        ("iceman", ()),
    ),
}


def curated_levels(provider: str, model: str) -> list[str]:
    """Return documented levels for a provider/model pair, or an empty list."""
    table = CURATED_LEVELS.get((provider or "").strip().lower())
    if not table or not model:
        return []
    name = model.strip().lower()
    for pattern, levels in table:
        if name == pattern or name.startswith(pattern):
            return list(levels)
    return []


def provider_for_route(route_id: str) -> str:
    """Return the bare provider name for a route id."""
    if not route_id:
        return ""
    if ":" in route_id:
        return route_id.split(":", 1)[1]
    return route_id


# ---------------------------------------------------------------------------
# Normalisation helpers
# ---------------------------------------------------------------------------


def order_levels(levels: Any) -> list[str]:
    """Keep known levels only, in canonical order."""
    if not isinstance(levels, (list, tuple, set)):
        return []
    present = {str(level).strip().lower() for level in levels}
    return [level for level in CANONICAL_LEVELS if level in present]


def _levels_from_thinking(thinking: Any) -> list[str]:
    """Convert a proxy ``thinking`` block into named levels."""
    if not isinstance(thinking, dict):
        return []
    named = order_levels(thinking.get("levels"))
    if named:
        return named
    tmin = thinking.get("min")
    tmax = thinking.get("max")
    if not isinstance(tmin, int) or not isinstance(tmax, int) or tmax <= 0:
        return []
    derived = [name for name, budget in _BUDGET_ORDER if tmin <= budget <= tmax]
    if thinking.get("zero_allowed") and "none" not in derived:
        derived.insert(0, "none")
    return order_levels(derived)


def _lookup(table: dict[str, list[str]] | None, model: str) -> list[str] | None:
    if not table:
        return None
    key = model.strip().lower()
    if key in table:
        return list(table[key])
    for suffix in ("-high", "-medium", "-low"):
        if key.endswith(suffix):
            base = key[: -len(suffix)]
            if base in table:
                return list(table[base])
    return None


def _proxy_channel(route_id: str) -> str | None:
    if route_id.startswith("oauth:"):
        return route_id.split(":", 1)[1] or None
    if route_id == "direct:aistudio":
        return "aistudio"
    if route_id == "direct:anthropic":
        return "claude"
    return None


# ---------------------------------------------------------------------------
# Cached fetchers
# ---------------------------------------------------------------------------


async def _cached(key: str, fetcher: Callable[[], Awaitable[Any]]) -> Any:
    cached = _cache.get(key)
    if cached is not None and time.monotonic() - cached[0] < _CACHE_TTL:
        return cached[1]
    try:
        value = await asyncio.wait_for(fetcher(), timeout=_FETCH_TIMEOUT)
    except Exception as exc:
        logger.debug("Model capability fetch failed for %s: %s", key, exc)
        value = None
    _cache[key] = (time.monotonic(), value)
    return value


async def _proxy_definitions(channel: str) -> dict[str, list[str]] | None:
    async def fetch() -> dict[str, list[str]] | None:
        from app.services.proxy_supervisor import get_proxy_supervisor

        supervisor = get_proxy_supervisor()
        if not getattr(supervisor, "is_running", False):
            return None
        client = supervisor.get_management_client()
        data = await client.get_model_definitions(channel)
        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            return None
        table: dict[str, list[str]] = {}
        for entry in models:
            if not isinstance(entry, dict):
                continue
            model_id = entry.get("id") or entry.get("name")
            if not isinstance(model_id, str) or not model_id:
                continue
            table[model_id.strip().lower()] = _levels_from_thinking(entry.get("thinking"))
        return table

    return await _cached(f"proxy:{channel}", fetch)


async def _gateway_levels(url: str) -> dict[str, list[str]] | None:
    async def fetch() -> dict[str, list[str]] | None:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return None
        table: dict[str, list[str]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if not isinstance(model_id, str) or not model_id:
                continue
            capabilities = item.get("capabilities") or {}
            reasoning = capabilities.get("reasoning") or {}
            table[model_id.strip().lower()] = order_levels(reasoning.get("effort"))
        return table

    return await _cached(f"gateway:{url}", fetch)


async def _deepseek_levels() -> dict[str, list[str]] | None:
    async def fetch() -> dict[str, list[str]] | None:
        from app.services.ai_config import get_dynamic_ai_api_key

        api_key = await get_dynamic_ai_api_key("deepseek")
        if not api_key or api_key == "none":
            return None
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            resp = await client.get(
                _DEEPSEEK_URL, headers={"Authorization": f"Bearer {api_key}"}
            )
            resp.raise_for_status()
            data = resp.json()
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return None
        table: dict[str, list[str]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if not isinstance(model_id, str) or not model_id:
                continue
            effort = item.get("effort") or {}
            table[model_id.strip().lower()] = order_levels(effort.get("supported_levels"))
        return table

    return await _cached("provider:deepseek", fetch)


async def _openrouter_levels() -> dict[str, list[str]] | None:
    async def fetch() -> dict[str, list[str]] | None:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            resp = await client.get(_OPENROUTER_URL)
            resp.raise_for_status()
            data = resp.json()
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return None
        table: dict[str, list[str]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if not isinstance(model_id, str) or not model_id:
                continue
            reasoning = item.get("reasoning") or {}
            table[model_id.strip().lower()] = order_levels(reasoning.get("supported_efforts"))
        return table

    return await _cached("provider:openrouter", fetch)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _strip_route_prefix(route_id: str, model: str) -> str:
    name = (model or "").strip()
    prefix = f"{route_id}/"
    if prefix and name.startswith(prefix):
        return name[len(prefix) :]
    if name.startswith("blm:") and "/" in name:
        return name.split("/", 1)[1]
    return name


async def get_model_levels(route_id: str, model: str) -> list[str]:
    """Return the ordered reasoning levels the model accepts.

    An empty list means the app must omit ``reasoning_effort``.
    """
    upstream = _strip_route_prefix(route_id, model)
    if not upstream:
        return []

    channel = _proxy_channel(route_id)
    if channel:
        levels = _lookup(await _proxy_definitions(channel), upstream)
        if levels is not None:
            return levels

    gateway_url = _GATEWAY_URLS.get(route_id)
    if gateway_url:
        levels = _lookup(await _gateway_levels(gateway_url), upstream)
        if levels is not None:
            return levels

    if route_id == "direct:deepseek":
        levels = _lookup(await _deepseek_levels(), upstream)
        if levels is not None:
            return levels

    if route_id == "direct:openrouter":
        levels = _lookup(await _openrouter_levels(), upstream)
        if levels is not None:
            return levels

    return curated_levels(provider_for_route(route_id), upstream)


async def get_model_levels_map(route_id: str, models: list[str]) -> dict[str, list[str]]:
    """Return ``{model: levels}`` for several models of one route."""
    return {model: await get_model_levels(route_id, model) for model in models}


def _tools_block_effort(model: str) -> bool:
    """GPT-6 and GPT-5.6 reject graded effort on Chat Completions with tools."""
    name = model.strip().lower()
    return name.startswith("gpt-6") or name.startswith("gpt-5.6")


async def resolve_effective_level(
    route_id: str,
    model: str,
    requested: str | None,
    *,
    has_tools: bool = False,
) -> str | None:
    """Map a requested level to one the model supports.

    Order: the requested level, then ``medium``, then ``high``, then the highest
    level the model accepts. ``None`` means omit the parameter.
    """
    if not requested:
        return None
    level = str(requested).strip().lower()
    if level in ("", "default", "auto"):
        return None
    if level not in CANONICAL_LEVELS:
        return None
    if has_tools and _tools_block_effort(model):
        return None

    levels = await get_model_levels(route_id, model)
    if not levels:
        return None
    if level in levels:
        return level
    if DEFAULT_LEVEL in levels:
        return DEFAULT_LEVEL
    if "high" in levels:
        return "high"
    graded = [candidate for candidate in levels if candidate != "none"]
    return graded[-1] if graded else None
