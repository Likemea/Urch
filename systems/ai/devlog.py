# systems/ai/devlog.py
"""
Structured, privacy-safe AI pipeline telemetry logging.

Logs metadata only (IDs, timings, model/router/safeguard verdicts) by default.
Raw prompt/response previews are emitted only when URCH_DEBUG_CONTENT=1.
"""

from __future__ import annotations

import os
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

current_req_id: ContextVar[str | None] = ContextVar("current_req_id", default=None)
current_req_source: ContextVar[dict[str, Any] | None] = ContextVar(
    "current_req_source", default=None
)

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_WS_RE = re.compile(r"\s+")
_MAX_PREVIEW_CHARS = 160


def is_content_debug_enabled() -> bool:
    """Return True only when local opt-in content logging is explicitly enabled."""
    return os.getenv("URCH_DEBUG_CONTENT", "").strip().lower() in _TRUTHY


def _preview(text: Any, max_len: int = _MAX_PREVIEW_CHARS) -> str:
    raw = _WS_RE.sub(" ", str(text or "")).strip()
    if len(raw) > max_len:
        raw = raw[: max_len - 3] + "..."
    return raw.replace('"', "'")


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%SZ")


def _prefix(req_id: str | None = None) -> str:
    rid = req_id or current_req_id.get() or "-"
    return f"{_utc_now()} [AI req={rid}]"


def _fmt_kv(fields: dict[str, Any]) -> str:
    parts: list[str] = []
    for k, v in fields.items():
        if v is None or v == "":
            continue
        if isinstance(v, float):
            parts.append(f"{k}={v:.2f}")
        else:
            parts.append(f"{k}={v}")
    return " ".join(parts)


@contextmanager
def ai_request_context(
    req_id: str | None = None,
    *,
    user_id: Any = None,
    guild_id: Any = None,
    channel_id: Any = None,
):
    """Bind a correlation ID and request source (guild/channel/user) to the current async task."""
    rid = req_id or uuid.uuid4().hex[:8]
    id_token = current_req_id.set(rid)
    source: dict[str, Any] = {
        "guild": guild_id if guild_id is not None else "dm",
        "ch": channel_id,
        "user": user_id,
    }
    has_source = any(v is not None for v in (user_id, guild_id, channel_id))
    src_token = current_req_source.set(source) if has_source else None
    try:
        yield rid
    finally:
        current_req_id.reset(id_token)
        if src_token is not None:
            current_req_source.reset(src_token)


def log_request_start(
    *,
    feature: str,
    user_id: Any = None,
    guild_id: Any = None,
    channel_id: Any = None,
    prompt: str = "",
    has_image: bool = False,
    req_id: str | None = None,
) -> None:
    fields: dict[str, Any] = {
        "feature": feature,
        "guild": guild_id if guild_id is not None else "dm",
        "ch": channel_id,
        "user": user_id,
        "chars": len(str(prompt or "")),
        "img": 1 if has_image else 0,
    }
    line = f"{_prefix(req_id)} start {_fmt_kv(fields)}"
    if is_content_debug_enabled():
        line += f' prompt="{_preview(prompt)}"'
    print(line)


def log_safeguard(
    *,
    phase: str,
    stage: str,
    verdict: str,
    policy: str = "None",
    latency_ms: float | None = None,
    reasoning: str | None = None,
    req_id: str | None = None,
) -> None:
    fields: dict[str, Any] = {
        "phase": phase,
        "stage": stage,
        "verdict": verdict,
        "policy": _preview(policy, 48).replace(" ", "_"),
        "ms": int(round(latency_ms)) if latency_ms is not None else None,
    }
    line = f"{_prefix(req_id)} guard {_fmt_kv(fields)}"
    if is_content_debug_enabled() and reasoning:
        line += f' reason="{_preview(reasoning)}"'
    print(line)


def log_decision(
    *,
    decision_model: str,
    pick: str,
    effort: str | None = None,
    needs_tools: bool | None = None,
    confidence: float | None = None,
    latency_ms: float | None = None,
    req_id: str | None = None,
) -> None:
    fields: dict[str, Any] = {
        "model": decision_model,
        "pick": pick,
        "effort": effort,
        "tools": needs_tools,
        "conf": confidence,
        "ms": int(round(latency_ms)) if latency_ms is not None else None,
    }
    print(f"{_prefix(req_id)} decision {_fmt_kv(fields)}")


def log_route(
    *,
    source: str,
    key: str,
    model_id: str,
    provider: str,
    req_id: str | None = None,
) -> None:
    fields = {
        "source": source,
        "key": key,
        "model": model_id,
        "provider": provider,
    }
    print(f"{_prefix(req_id)} route {_fmt_kv(fields)}")


def log_reply(
    *,
    model_id: str,
    status: str = "ok",
    response_text: str = "",
    files: int = 0,
    tools: list[str] | None = None,
    latency_ms: float | None = None,
    error: str | None = None,
    req_id: str | None = None,
) -> None:
    tool_str = ",".join(tools) if tools else None
    fields: dict[str, Any] = {
        "model": model_id,
        "status": status,
        "out_chars": len(str(response_text or "")),
        "files": files or None,
        "tools": tool_str,
        "ms": int(round(latency_ms)) if latency_ms is not None else None,
        "err": _preview(error, 80) if error else None,
    }
    line = f"{_prefix(req_id)} reply {_fmt_kv(fields)}"
    if is_content_debug_enabled() and response_text:
        line += f' preview="{_preview(response_text)}"'
    print(line)


def log_provider_call(
    *,
    provider: str,
    model_id: str,
    feature: str,
    user_id: Any = None,
    guild_id: Any = None,
    channel_id: Any = None,
    cost_usd: float = 0.0,
    latency_ms: float | None = None,
    status: str = "ok",
    error_code: str | None = None,
    req_id: str | None = None,
) -> None:
    """Emit a timestamped source+spend line for every provider API call (matches Pollinations Activity)."""
    src = current_req_source.get() or {}
    eff_guild = guild_id if guild_id is not None else src.get("guild")
    eff_ch = channel_id if channel_id is not None else src.get("ch")
    eff_user = user_id if user_id is not None else src.get("user")
    cost_str = f"${cost_usd:.6f}" if cost_usd > 0.0 else "$0"
    fields: dict[str, Any] = {
        "provider": provider,
        "model": model_id,
        "feature": feature,
        "guild": eff_guild,
        "ch": eff_ch,
        "user": eff_user,
        "cost": cost_str,
        "status": status,
        "ms": int(round(latency_ms)) if latency_ms is not None else None,
        "err": error_code,
    }
    print(f"{_prefix(req_id)} call {_fmt_kv(fields)}")
