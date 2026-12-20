# Urch/rate_limiter.py
"""
Per-user token bucket rate limiter with dynamic global scaling.
- Per-user RPS and RPM limits, configurable per model tier.
- Global dynamic multiplier: loosens when few users are active, tightens under load.
- All settings are runtime-adjustable via the /safety control panel.
"""

import time
from collections import defaultdict, deque

from systems.ai.catalog import catalog, compute_rate_limit_tier

# ───────────────────────────────
# MODEL TIERS
# ───────────────────────────────
# Static overrides for external providers + seed Pollinations baselines;
# all live Pollinations models also resolve dynamically via compute_rate_limit_tier().
DEFAULT_TIER_LIMITS = {
    "light": {
        "models": [
            "nvidia/nemotron-3.5-lightning",
            "openai/gpt-5-nano",
            "openai/gpt-6-luna",
            "openai/gpt-5.4-nano",
            "z-ai/glm-5.3-flash",
            "deepseek/deepseek-v4.1-flash",
            "gemma-4-26b-a4b-it",
            "gemma-4-31b-it",
            "gemini-3.5-flash-lite",
        ],
        "rps": 0.45,
        "rpm": 6,
    },
    "medium": {
        "models": [
            "openai/gpt-oss-20b",
            "qwen/qwen3.8-27b",
            "x-ai/grok-4.3",
        ],
        "rps": 0.25,
        "rpm": 4,
    },
    "heavy": {
        "models": [
            "openai/gpt-oss-120b",
            "google/gemini-3.8-flash",
            "openai/gpt-5.4-mini",
        ],
        "rps": 0.125,
        "rpm": 2,
    },
}


class UserBucket:
    """Tracks a single user's request timestamps for RPS/RPM enforcement."""

    __slots__ = ("timestamps", "last_active")

    def __init__(self, now: float = None):
        self.timestamps: list[float] = []
        self.last_active: float = now if now is not None else time.time()

    def _cleanup(self, now: float):
        """Remove timestamps older than 60 seconds."""
        cutoff = now - 60.0
        self.timestamps = [t for t in self.timestamps if t > cutoff]

    def check(
        self, now: float, rps: float, rpm: int, consume: bool = True
    ) -> tuple[bool, float, str]:
        """
        Check if a request is allowed.
        If consume is False, the request is not recorded (peek only).
        Returns: (allowed, wait_seconds, reason)
        """
        self._cleanup(now)

        if len(self.timestamps) >= rpm:
            oldest = self.timestamps[0]
            wait = 60.0 - (now - oldest)
            return False, max(0.1, wait), f"{rpm} requests/minute reached."

        if rps > 0 and self.timestamps:
            last = self.timestamps[-1]
            min_interval = 1.0 / rps
            elapsed = now - last
            if elapsed < min_interval:
                wait = min_interval - elapsed
                return False, max(0.1, wait), f"Max {rps:.1f} requests/second."

        if consume:
            self.timestamps.append(now)
            self.last_active = now
        return True, 0.0, ""

    def request_count_last_minute(self, now: float) -> int:
        self._cleanup(now)
        return len(self.timestamps)


class RateLimiter:
    """
    Combined per-user + dynamic global rate limiter.
    """

    def __init__(self):
        self.tier_limits = {k: dict(v) for k, v in DEFAULT_TIER_LIMITS.items()}
        self.users: dict[str, UserBucket] = defaultdict(UserBucket)
        self.enabled = True
        self.kill_switch = False

        self.dynamic_enabled = True
        self.low_usage_threshold = 2
        self.high_usage_threshold = 5
        self.low_multiplier = 1.5
        self.high_multiplier = 0.5

        self.total_requests = 0
        self.total_denied = 0
        self.start_time = time.time()

        # O(1) amortized active user tracking
        self._active_events: deque[tuple[float, str]] = deque()
        self._active_user_counts: dict[str, int] = {}

        # Periodic inactive user eviction (prune users inactive for > 10m)
        self.prune_interval = 60.0
        self.prune_idle_threshold = 600.0
        self._last_prune_time = self.start_time

    @property
    def uptime_seconds(self) -> float:
        return time.time() - self.start_time

    def _cleanup_active(self, now: float):
        """Remove events older than 60 seconds from the active window."""
        cutoff = now - 60.0
        while self._active_events and self._active_events[0][0] <= cutoff:
            _, uid = self._active_events.popleft()
            cnt = self._active_user_counts.get(uid, 0)
            if cnt > 1:
                self._active_user_counts[uid] = cnt - 1
            elif cnt == 1:
                del self._active_user_counts[uid]

    def _record_active(self, user_id: str, now: float):
        """Record an allowed consumed request in the active window."""
        self._active_events.append((now, user_id))
        self._active_user_counts[user_id] = self._active_user_counts.get(user_id, 0) + 1

    def _rebuild_active_tracking(self, now: float):
        """Rebuild active window from user buckets if clock moved backwards."""
        self._active_events.clear()
        self._active_user_counts.clear()
        cutoff = now - 60.0
        events = []
        for uid, b in self.users.items():
            for ts in b.timestamps:
                if ts > cutoff:
                    events.append((ts, uid))
        events.sort()
        for ts, uid in events:
            self._active_events.append((ts, uid))
            self._active_user_counts[uid] = self._active_user_counts.get(uid, 0) + 1

    def _get_active_users(self, now: float) -> int:
        """Count users with activity in the last 60 seconds in O(1) amortized time."""
        if not self.users:
            self._active_events.clear()
            self._active_user_counts.clear()
            return 0
        if self._active_events and self._active_events[-1][0] > now:
            self._rebuild_active_tracking(now)
        else:
            self._cleanup_active(now)
        return len(self._active_user_counts)

    def prune_inactive(self, now: float = None, max_idle: float = None) -> int:
        """
        Periodically evict inactive users from self.users so memory does not grow unbounded.
        Prunes buckets with no requests in the last max_idle seconds (default: 600s / 10 minutes).
        """
        if now is None:
            now = time.time()
        if max_idle is None:
            max_idle = self.prune_idle_threshold
        cutoff = now - max_idle
        stale = [uid for uid, b in self.users.items() if b.last_active < cutoff]
        for uid in stale:
            del self.users[uid]
            self._active_user_counts.pop(uid, None)
        self._last_prune_time = now
        return len(stale)

    def _get_dynamic_multiplier(self, now: float) -> float:
        """Calculate the dynamic multiplier based on current usage."""
        if not self.dynamic_enabled:
            return 1.0

        active = self._get_active_users(now)

        if active <= self.low_usage_threshold:
            return self.low_multiplier
        elif active >= self.high_usage_threshold:
            return self.high_multiplier
        else:
            ratio = (active - self.low_usage_threshold) / (
                self.high_usage_threshold - self.low_usage_threshold
            )
            return self.low_multiplier + ratio * (self.high_multiplier - self.low_multiplier)

    def _get_tier_for_model(self, model_id: str) -> str:
        """Look up which tier a model belongs to, using live catalog pricing for dynamic Pollinations models."""
        for tier_key, tier_data in self.tier_limits.items():
            if model_id in tier_data.get("models", []):
                return tier_key
        entry = catalog.get_entry_by_id(model_id)
        if entry is not None:
            return compute_rate_limit_tier(entry)
        return "medium"

    def check(
        self, user_id: str, model_id: str = None, tier: str = None, consume: bool = True
    ) -> tuple[bool, float, str]:
        """
        Main entry point: check if user_id is allowed to make a request.
        `tier` overrides the model lookup. With consume=False the request is
        not recorded and stats are untouched (use for pre-gating).
        Returns: (allowed, wait_seconds, reason)
        """
        if self.kill_switch:
            return False, 0.0, "⛔ Urch responses are temporarily disabled."

        if not self.enabled:
            return True, 0.0, ""

        now = time.time()
        if now - self._last_prune_time >= self.prune_interval:
            self.prune_inactive(now)

        if consume:
            self.total_requests += 1

        if tier is None:
            tier = self._get_tier_for_model(model_id) if model_id else "medium"
        tier_cfg = self.tier_limits.get(tier, self.tier_limits["medium"])

        multiplier = self._get_dynamic_multiplier(now)
        effective_rps = tier_cfg["rps"] * multiplier
        effective_rpm = max(1, int(tier_cfg["rpm"] * multiplier))

        bucket = self.users[user_id]
        allowed, wait, reason = bucket.check(now, effective_rps, effective_rpm, consume=consume)

        if allowed and consume:
            self._record_active(user_id, now)

        if not allowed and consume:
            self.total_denied += 1

        return allowed, wait, reason

    def peek(self, user_id: str, tier: str = "light") -> tuple[bool, float, str]:
        """Non-consuming pre-check against the most lenient tier by default.
        If this fails, the request would fail for every tier."""
        return self.check(user_id, tier=tier, consume=False)

    def get_stats(self) -> dict:
        """Return stats for the /safety dashboard."""
        now = time.time()
        active = self._get_active_users(now)
        multiplier = self._get_dynamic_multiplier(now)

        return {
            "enabled": self.enabled,
            "kill_switch": self.kill_switch,
            "dynamic_enabled": self.dynamic_enabled,
            "total_requests": self.total_requests,
            "total_denied": self.total_denied,
            "active_users": active,
            "dynamic_multiplier": round(multiplier, 2),
            "uptime_seconds": self.uptime_seconds,
            "tier_limits": {
                k: {"rps": v["rps"], "rpm": v["rpm"]} for k, v in self.tier_limits.items()
            },
        }

    def set_tier_limit(self, tier: str, rps: float = None, rpm: int = None):
        """Update tier limits at runtime."""
        if tier in self.tier_limits:
            if rps is not None:
                self.tier_limits[tier]["rps"] = rps
            if rpm is not None:
                self.tier_limits[tier]["rpm"] = rpm

    def get_user_stats(self, user_id: str) -> dict:
        """Get per-user rate limit info."""
        now = time.time()
        bucket = self.users.get(user_id)
        if not bucket:
            return {"requests_last_minute": 0}
        return {"requests_last_minute": bucket.request_count_last_minute(now)}

    def reset_user(self, user_id: str):
        """Reset a user's rate limit bucket."""
        if user_id in self.users:
            del self.users[user_id]
        if user_id in self._active_user_counts:
            del self._active_user_counts[user_id]

    def benchmark(self, user_count: int = 5000, check_count: int = 1000) -> float:
        """
        Benchmark average check latency in milliseconds with a given number of users.

        >>> rl = RateLimiter()
        >>> ms_5k = rl.benchmark(user_count=5000, check_count=500)
        >>> ms_5k < 1.0
        True
        >>> ms_10k = rl.benchmark(user_count=10000, check_count=500)
        >>> ms_10k < 1.0
        True
        >>> evicted = rl.prune_inactive(max_idle=60.0)
        >>> evicted >= 10000
        True
        """
        now = time.time()
        for i in range(user_count):
            self.users[f"bench_user_{i}"] = UserBucket(now=now - 120.0)

        t0 = time.perf_counter()
        for i in range(check_count):
            self.check(f"active_user_{i % 50}", consume=True)
        t1 = time.perf_counter()

        avg_ms = ((t1 - t0) / check_count) * 1000.0
        return avg_ms


rate_limiter = RateLimiter()
