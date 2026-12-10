# systems/ai/quota.py
"""Provider-agnostic per-user compute quota (5h session + 7d rolling-anchor)."""

from __future__ import annotations

import time
from typing import Any

from systems.core import config
from systems.core.database import db

WINDOW_5H_SECONDS = 5 * 3600
WINDOW_7D_SECONDS = 7 * 86400
OWNER_ID = "477168479812845568"
WARNING_THRESHOLD_PCT = 80.0
_MAX_CACHE_USERS = 2048


def render_progress_bar(pct: float, width: int = 10) -> str:
    clamped = max(0.0, min(100.0, float(pct)))
    filled = int(round((clamped / 100.0) * width))
    return "▓" * filled + "░" * (width - filled)


def format_quota_lines(status: dict[str, Any], *, show_usd: bool = False) -> str:
    """Format compact 5h and 7d quota bars with Discord relative reset timestamps."""
    lines: list[str] = []
    for label, pct_key, used_key, cap_key, reset_key in (
        ("5h", "pct_5h", "used_5h_usd", "cap_5h_usd", "reset_5h_at"),
        ("7d", "pct_7d", "used_7d_usd", "cap_7d_usd", "reset_7d_at"),
    ):
        pct = float(status.get(pct_key, 0.0))
        bar = render_progress_bar(pct)
        reset_at = status.get(reset_key)
        reset_str = f"resets <t:{int(reset_at)}:R>" if reset_at else "ready"
        if show_usd:
            used = float(status.get(used_key, 0.0))
            cap = float(status.get(cap_key, 0.0))
            lines.append(f"`{label}` {bar} **{pct:.0f}%** (`${used:.4f}/${cap:.2f}`) • {reset_str}")
        else:
            lines.append(f"`{label}` {bar} **{pct:.0f}%** • {reset_str}")
    if status.get("bypassed"):
        lines.append("*Owner bypass active*")
    return "\n".join(lines)


def format_exhausted_notice(status: dict[str, Any], *, fallback_label: str | None = None) -> str:
    """Concise notice when a user's 5h or 7d compute quota is exhausted."""
    win = status.get("limiting_window") or "5h"
    reset_at = status.get("limiting_reset_at")
    parts = [f"{win} quota reached"]
    if reset_at:
        parts.append(f"resets <t:{int(reset_at)}:R>")
    if fallback_label:
        parts.append(fallback_label)
    return " • ".join(parts)


def format_warning_footer(status: dict[str, Any]) -> str | None:
    """Return a subtle warning string when a user is at >=80% quota, else None."""
    if not status.get("enabled") or status.get("bypassed") or status.get("exhausted"):
        return None
    pct_5h = float(status.get("pct_5h", 0.0))
    pct_7d = float(status.get("pct_7d", 0.0))
    if pct_5h < WARNING_THRESHOLD_PCT and pct_7d < WARNING_THRESHOLD_PCT:
        return None
    if pct_7d >= pct_5h:
        win, pct, reset_at = "7d", pct_7d, status.get("reset_7d_at")
    else:
        win, pct, reset_at = "5h", pct_5h, status.get("reset_5h_at")
    if reset_at:
        return f"{win} quota: {pct:.0f}% • resets <t:{int(reset_at)}:R>"
    return f"{win} quota: {pct:.0f}%"


class ComputeQuotaManager:
    """Tracks per-user 5h and 7d metered compute budgets backed by `ai_usage_metrics`."""

    def __init__(self) -> None:
        self.enabled: bool = True
        self.owner_bypass: bool = True
        self.cap_5h_usd: float = max(0.0, float(getattr(config, "QUOTA_5H_CAP_USD", 0.10)))
        self.cap_7d_usd: float = max(0.0, float(getattr(config, "QUOTA_7D_CAP_USD", 0.30)))
        # Per-user cached snapshot: user_id -> (w5_start, w7_start, used_5h, used_7d)
        self._cache: dict[str, tuple[float | None, float | None, float, float]] = {}
        # Fallback in-memory ledger used only when SQLite is not connected (e.g. unit tests).
        self._mem_windows: dict[str, tuple[float | None, float | None]] = {}
        self._mem_events: dict[str, list[tuple[float, float]]] = {}

    def clear_cache(self, user_id: str | None = None) -> None:
        if user_id is None:
            self._cache.clear()
            self._mem_windows.clear()
            self._mem_events.clear()
        else:
            uid = str(user_id)
            self._cache.pop(uid, None)
            self._mem_windows.pop(uid, None)
            self._mem_events.pop(uid, None)

    def _evict_cache_if_needed(self) -> None:
        if len(self._cache) >= _MAX_CACHE_USERS:
            self._cache.clear()

    def is_owner_bypassed(self, user_id: str | None) -> bool:
        return bool(self.owner_bypass and user_id is not None and str(user_id) == OWNER_ID)

    def set_caps(self, *, cap_5h_usd: float | None = None, cap_7d_usd: float | None = None) -> None:
        if cap_5h_usd is not None:
            self.cap_5h_usd = max(0.0, float(cap_5h_usd))
        if cap_7d_usd is not None:
            self.cap_7d_usd = max(0.0, float(cap_7d_usd))

    async def on_metered_usage(
        self, user_id: str | None, cost_usd: float, timestamp: float | None = None
    ) -> None:
        """Anchor active 5h/7d windows on first metered spend and invalidate user cache."""
        if not user_id or cost_usd <= 0.0:
            return
        uid = str(user_id)
        ts = float(timestamp if timestamp is not None else time.time())

        if db.conn is not None:
            try:
                w5, w7 = await db.get_user_quota_windows(uid)
                new_w5 = ts if (w5 is None or ts >= w5 + WINDOW_5H_SECONDS) else w5
                new_w7 = ts if (w7 is None or ts >= w7 + WINDOW_7D_SECONDS) else w7
                if new_w5 != w5 or new_w7 != w7:
                    await db.set_user_quota_windows(uid, new_w5, new_w7)
            except Exception as exc:
                print(f"[Quota] Failed to update window anchor for {uid}: {exc}")
            self._cache.pop(uid, None)
            return

        # In-memory fallback when SQLite is offline.
        w5, w7 = self._mem_windows.get(uid, (None, None))
        new_w5 = ts if (w5 is None or ts >= w5 + WINDOW_5H_SECONDS) else w5
        new_w7 = ts if (w7 is None or ts >= w7 + WINDOW_7D_SECONDS) else w7
        self._mem_windows[uid] = (new_w5, new_w7)
        events = self._mem_events.setdefault(uid, [])
        events.append((ts, float(cost_usd)))
        cutoff = ts - WINDOW_7D_SECONDS
        if len(events) > 64:
            self._mem_events[uid] = [(t, c) for t, c in events if t >= cutoff]
        self._cache.pop(uid, None)

    async def _load_usage(
        self, uid: str, now: float
    ) -> tuple[float | None, float | None, float, float]:
        cached = self._cache.get(uid)
        if cached is not None:
            w5, w7, u5, u7 = cached
            w5_expired = w5 is not None and now >= w5 + WINDOW_5H_SECONDS
            w7_expired = w7 is not None and now >= w7 + WINDOW_7D_SECONDS
            if not w5_expired and not w7_expired:
                return w5, w7, u5, u7

        if db.conn is not None:
            try:
                w5, w7 = await db.get_user_quota_windows(uid)
                w5_active = w5 is not None and now < w5 + WINDOW_5H_SECONDS
                w7_active = w7 is not None and now < w7 + WINDOW_7D_SECONDS
                u5 = await db.get_user_metered_spend_since(uid, w5) if w5_active else 0.0
                u7 = await db.get_user_metered_spend_since(uid, w7) if w7_active else 0.0
                eff_w5 = w5 if w5_active else None
                eff_w7 = w7 if w7_active else None
                self._evict_cache_if_needed()
                self._cache[uid] = (eff_w5, eff_w7, u5, u7)
                return eff_w5, eff_w7, u5, u7
            except Exception as exc:
                print(f"[Quota] DB lookup failed for {uid}: {exc}")
                return None, None, 0.0, 0.0

        w5, w7 = self._mem_windows.get(uid, (None, None))
        w5_active = w5 is not None and now < w5 + WINDOW_5H_SECONDS
        w7_active = w7 is not None and now < w7 + WINDOW_7D_SECONDS
        events = self._mem_events.get(uid, [])
        u5 = sum(c for t, c in events if w5_active and t >= w5) if w5_active else 0.0
        u7 = sum(c for t, c in events if w7_active and t >= w7) if w7_active else 0.0
        eff_w5 = w5 if w5_active else None
        eff_w7 = w7 if w7_active else None
        self._evict_cache_if_needed()
        self._cache[uid] = (eff_w5, eff_w7, u5, u7)
        return eff_w5, eff_w7, u5, u7

    async def get_status(self, user_id: str | None, *, now: float | None = None) -> dict[str, Any]:
        """Return full 5h + 7d quota status dict for a user."""
        ts = float(now if now is not None else time.time())
        bypassed = self.is_owner_bypassed(user_id)
        if not user_id:
            w5, w7, u5, u7 = None, None, 0.0, 0.0
        else:
            w5, w7, u5, u7 = await self._load_usage(str(user_id), ts)

        cap5 = self.cap_5h_usd
        cap7 = self.cap_7d_usd
        pct5 = min(100.0, (u5 / cap5) * 100.0) if cap5 > 0.0 else (100.0 if u5 > 0.0 else 0.0)
        pct7 = min(100.0, (u7 / cap7) * 100.0) if cap7 > 0.0 else (100.0 if u7 > 0.0 else 0.0)

        ex5 = cap5 <= 0.0 or u5 >= cap5
        ex7 = cap7 <= 0.0 or u7 >= cap7
        reset5 = int(w5 + WINDOW_5H_SECONDS) if w5 is not None else None
        reset7 = int(w7 + WINDOW_7D_SECONDS) if w7 is not None else None

        exhausted = self.enabled and (not bypassed) and (ex5 or ex7)
        if ex7:
            limiting_window = "7d"
            limiting_reset = reset7
        elif ex5:
            limiting_window = "5h"
            limiting_reset = reset5
        else:
            limiting_window = None
            limiting_reset = None

        return {
            "enabled": self.enabled,
            "bypassed": bypassed,
            "cap_5h_usd": round(cap5, 4),
            "cap_7d_usd": round(cap7, 4),
            "used_5h_usd": round(u5, 6),
            "used_7d_usd": round(u7, 6),
            "pct_5h": round(pct5, 1),
            "pct_7d": round(pct7, 1),
            "reset_5h_at": reset5,
            "reset_7d_at": reset7,
            "exhausted_5h": ex5,
            "exhausted_7d": ex7,
            "exhausted": exhausted,
            "limiting_window": limiting_window,
            "limiting_reset_at": limiting_reset,
        }

    async def can_use_metered(
        self, user_id: str | None, *, now: float | None = None
    ) -> tuple[bool, dict[str, Any]]:
        """Check whether `user_id` has remaining compute quota for a metered call."""
        status = await self.get_status(user_id, now=now)
        return (not status["exhausted"]), status

    async def reset_user(self, user_id: str | None = None) -> int:
        """Reset quota windows for one user (or all users if `user_id` is None)."""
        self.clear_cache(user_id)
        if db.conn is not None:
            try:
                return await db.reset_user_quota_windows(user_id)
            except Exception as exc:
                print(f"[Quota] Failed to reset quota windows: {exc}")
        return 0


compute_quota = ComputeQuotaManager()
