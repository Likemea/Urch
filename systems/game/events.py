# systems/game/events.py
"""Seasonal event windows and global modifiers."""

from __future__ import annotations

import datetime
import time

CHRISTMAS_RARITY_IDS = frozenset(
    {
        "gingerbread",
        "jingle_bells",
        "sleigh_ride",
        "north_star",
        "santa_claus",
    }
)


def is_christmas_event(now: float | None = None) -> bool:
    """Active annually from Dec 1 through Jan 5 (UTC)."""
    ts = time.time() if now is None else float(now)
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    return dt.month == 12 or (dt.month == 1 and dt.day <= 5)


def get_event_luck_multiplier(now: float | None = None) -> float:
    return 2.0 if is_christmas_event(now) else 1.0


def get_event_biome_cooldown_multiplier(now: float | None = None) -> float:
    return 0.5 if is_christmas_event(now) else 1.0


def get_active_event_banner(now: float | None = None) -> str | None:
    if is_christmas_event(now):
        return "🎄 Christmas Event (x2 Luck)"
    return None
