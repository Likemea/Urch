# systems/ai/usage.py
"""
Centralized AI usage & estimated Quest Pollen budget tracker.
Records per-call telemetry in memory (for burst RPM diagnostics) and SQLite
(for multi-window budget analysis in /safety), plus live Pollinations account checks.
"""

from __future__ import annotations

import time
from collections import deque
from contextvars import ContextVar
from typing import Any

import aiohttp

from systems.ai.catalog import catalog
from systems.ai.devlog import log_provider_call
from systems.core import config
from systems.core.database import db

POLLINATIONS_BALANCE_URL = "https://gen.pollinations.ai/account/balance"
POLLINATIONS_KEY_URL = "https://gen.pollinations.ai/account/key"
VERTEX_PROVIDERS = ("vertex", "vertex_anthropic", "vertex_meta")

# Async-task-scoped context so agent loops attribute usage without breaking 2-arg call_provider mocks.
current_usage_user_id: ContextVar[str | None] = ContextVar("current_usage_user_id", default=None)
current_usage_feature: ContextVar[str | None] = ContextVar("current_usage_feature", default=None)


def _to_float(val: Any) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def estimate_cost_usd(
    model_id: str,
    *,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cached_tokens: int = 0,
    units: float = 0.0,
    modality: str = "text",
    entry: dict[str, Any] | None = None,
) -> tuple[float, str]:
    """Estimate Pollen/USD cost and return (estimated_usd, access_tier)."""
    info = entry or catalog.get_entry_by_id(model_id)
    if not info:
        return 0.0, "unknown"

    access_tier = str(info.get("access_tier") or "external")
    if access_tier in ("free", "external"):
        return 0.0, access_tier

    pricing = info.get("pricing") or {}

    if modality in ("text", "decision"):
        billable_prompt = max(0, int(prompt_tokens) - int(cached_tokens))
        prompt_rate = _to_float(pricing.get("promptTextTokens"))
        cached_rate = _to_float(pricing.get("promptCachedTokens")) or prompt_rate
        comp_rate = _to_float(pricing.get("completionTextTokens"))
        cost = (
            billable_prompt * prompt_rate
            + max(0, int(cached_tokens)) * cached_rate
            + max(0, int(completion_tokens)) * comp_rate
        )
        return round(cost, 8), access_tier

    if modality == "image":
        img_rate = _to_float(pricing.get("completionImageTokens"))
        count = units if units > 0 else 1.0
        cost = img_rate * count if info.get("flat_rate", True) else img_rate * 1024.0 * count
        return round(cost, 8), access_tier

    if modality == "tts":
        tts_rate = _to_float(pricing.get("completionAudioTokens"))
        return round(tts_rate * max(0.0, units), 8), access_tier

    if modality == "stt":
        stt_rate = _to_float(pricing.get("promptAudioSeconds"))
        return round(stt_rate * max(0.0, units), 8), access_tier

    if modality == "mcp":
        # `units` = runtime seconds for container MCPs (`visuals`, `ffmpeg`), 0 for free MCPs.
        rate = _to_float(pricing.get("runtimePerSecond"))
        if rate > 0.0:
            return round(rate * max(0.0, units), 8), "quest"
        per_call = _to_float(pricing.get("perCall"))
        if per_call > 0.0:
            return round(per_call * max(1.0, units), 8), "quest"
        return 0.0, "free"

    if modality == "sandbox":
        # `units` = active execution seconds. Paused sandboxes bill $0.
        rate = _to_float(pricing.get("runtimePerSecond"))
        return round(rate * max(0.0, units), 8), "quest"

    return 0.0, access_tier


class UsageTracker:
    """Tracks bursty AI traffic and Quest Pollen spend centrally."""

    def __init__(self) -> None:
        self._recent_ts: deque[float] = deque(maxlen=2000)
        self.session_requests: int = 0
        self.session_errors: int = 0
        self.session_fallbacks: int = 0
        self.session_estimated_usd: float = 0.0
        self.session_vertex_usd: float = 0.0
        self.session_vertex_requests: int = 0

    def _record_burst_tick(self, now: float) -> None:
        self._recent_ts.append(now)
        cutoff = now - 3600.0
        while self._recent_ts and self._recent_ts[0] < cutoff:
            self._recent_ts.popleft()

    def current_rpm(self, now: float | None = None) -> int:
        ts = now if now is not None else time.time()
        cutoff = ts - 60.0
        return sum(1 for t in self._recent_ts if t >= cutoff)

    def peak_rpm_last_hour(self) -> int:
        if not self._recent_ts:
            return 0
        buckets: dict[int, int] = {}
        for t in self._recent_ts:
            minute = int(t // 60)
            buckets[minute] = buckets.get(minute, 0) + 1
        return max(buckets.values(), default=0)

    async def record(
        self,
        *,
        feature: str,
        provider: str,
        model_id: str,
        user_id: str | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cached_tokens: int = 0,
        units: float = 0.0,
        modality: str = "text",
        latency_ms: float = 0.0,
        status: str = "ok",
        error_code: str | None = None,
        entry: dict[str, Any] | None = None,
    ) -> float:
        """Record one AI call to in-memory counters and SQLite. Never raises on DB error."""
        now = time.time()
        self._record_burst_tick(now)

        effective_user = user_id if user_id is not None else current_usage_user_id.get()
        effective_feature = feature
        if feature == "chat":
            ctx_feature = current_usage_feature.get()
            if ctx_feature:
                effective_feature = ctx_feature

        cost_usd, access_tier = estimate_cost_usd(
            model_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            units=units,
            modality=modality,
            entry=entry,
        )

        self.session_requests += 1
        self.session_estimated_usd += cost_usd
        if provider in VERTEX_PROVIDERS:
            self.session_vertex_usd += cost_usd
            self.session_vertex_requests += 1
        if status == "error":
            self.session_errors += 1
        elif status == "fallback":
            self.session_fallbacks += 1

        if db.conn is not None:
            try:
                await db.record_ai_usage(
                    timestamp=now,
                    feature=effective_feature,
                    provider=provider,
                    model_id=model_id,
                    access_tier=access_tier,
                    user_id=str(effective_user) if effective_user is not None else None,
                    prompt_tokens=int(prompt_tokens or 0),
                    completion_tokens=int(completion_tokens or 0),
                    units=float(units or 0.0),
                    estimated_cost_usd=cost_usd,
                    latency_ms=round(float(latency_ms), 1),
                    status=status,
                    error_code=error_code,
                )
            except Exception as exc:
                print(f"[Usage] DB record failed: {exc}")

        if cost_usd > 0.0 and effective_user is not None:
            try:
                from systems.ai.quota import compute_quota

                await compute_quota.on_metered_usage(str(effective_user), cost_usd, now)
            except Exception as exc:
                print(f"[Usage] Quota update failed: {exc}")

        log_provider_call(
            provider=provider,
            model_id=model_id,
            feature=effective_feature,
            user_id=effective_user,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            status=status,
            error_code=error_code,
        )

        return cost_usd

    async def get_summary(self, hours: int = 24) -> dict[str, Any]:
        """Return centralized usage summary from SQLite enriched with live RPM stats."""
        base = {
            "hours": hours,
            "total_requests": 0,
            "ok_requests": 0,
            "fallback_requests": 0,
            "error_requests": 0,
            "free_requests": 0,
            "quest_requests": 0,
            "external_requests": 0,
            "vertex_requests": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "estimated_cost_usd": 0.0,
            "avg_latency_ms": 0.0,
            "peak_rpm": self.peak_rpm_last_hour(),
            "current_rpm": self.current_rpm(),
            "top_models": [],
            "top_features": [],
            "top_users": [],
        }
        if db.conn is None:
            return base
        try:
            summary = await db.get_ai_usage_summary(hours=hours)
            summary["current_rpm"] = self.current_rpm()
            summary["peak_rpm"] = max(summary.get("peak_rpm", 0), self.peak_rpm_last_hour())
            return summary
        except Exception as exc:
            print(f"[Usage] Summary query failed: {exc}")
            return base

    async def get_vertex_monthly_status(self) -> dict[str, Any]:
        """Return current UTC month Agent Platform (Vertex) spend vs configured monthly cap."""
        cap = max(0.0, float(getattr(config, "VERTEX_MONTHLY_CAP_USD", 5.0)))
        spend = self.session_vertex_usd
        requests = self.session_vertex_requests
        prompt_tokens = 0
        completion_tokens = 0

        if db.conn is not None:
            try:
                monthly = await db.get_provider_monthly_spend(VERTEX_PROVIDERS)
                spend = float(monthly.get("spend_usd") or 0.0)
                requests = int(monthly.get("requests") or 0)
                prompt_tokens = int(monthly.get("prompt_tokens") or 0)
                completion_tokens = int(monthly.get("completion_tokens") or 0)
            except Exception as exc:
                print(f"[Usage] Vertex monthly spend query failed: {exc}")

        remaining = max(0.0, cap - spend)
        return {
            "spend_usd": round(spend, 6),
            "cap_usd": round(cap, 2),
            "remaining_usd": round(remaining, 6),
            "capped": spend >= cap,
            "requests": requests,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }

    async def is_vertex_capped(self) -> bool:
        status = await self.get_vertex_monthly_status()
        return bool(status["capped"])


async def fetch_pollinations_account_status(
    session: aiohttp.ClientSession | None = None,
    timeout: int = 10,
) -> dict[str, Any]:
    """Query live Pollinations /account/balance and /account/key for /safety telemetry."""
    api_key = config.POLLINATIONS_API_KEY
    if not api_key:
        return {"ok": False, "error": "POLLINATIONS_API_KEY not configured"}

    headers = {"Authorization": f"Bearer {api_key}"}
    own_session = False
    result: dict[str, Any] = {"ok": False}

    try:
        if session is None:
            session = aiohttp.ClientSession()
            own_session = True

        async with session.get(
            POLLINATIONS_BALANCE_URL,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            if resp.status == 200:
                data = await resp.json()
                result["ok"] = True
                result["balance"] = data.get("balance")
                acct = data.get("accountBalance") or {}
                result["quest_balance"] = acct.get("tier")
                result["paid_balance"] = acct.get("paid")
                result["total_balance"] = acct.get("total")
                result["quest_restricted"] = acct.get("questPollenRestricted")
            else:
                result["error"] = f"Balance HTTP {resp.status}"

        async with session.get(
            POLLINATIONS_KEY_URL,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            if resp.status == 200:
                kdata = await resp.json()
                result["key_valid"] = kdata.get("valid")
                result["key_name"] = kdata.get("name")
                result["key_expires_at"] = kdata.get("expiresAt")
    except Exception as exc:
        result["error"] = str(exc)
    finally:
        if own_session and session is not None and not session.closed:
            await session.close()

    return result


usage_tracker = UsageTracker()
