# Urch/upgrades/__init__.py
import math

from .clover_upgrades import CLOVER_UPGRADES
from .industry_upgrades import (
    INDUSTRY_UPGRADES,
    get_autoroll_tank_seconds,
    get_refinery_slots,
)
from .luck_upgrades import (
    LUCK_UPGRADES,
    calculate_pit_luck_gain,
    get_pit_luck_divisor,
    get_pit_luck_multiplier,
)
from .roll_upgrades import ROLL_UPGRADES

UPGRADE_CATEGORIES = {
    "luck": LUCK_UPGRADES,
    "roll": ROLL_UPGRADES,
    "clover": CLOVER_UPGRADES,
    "industry": INDUSTRY_UPGRADES,
}


def get_upgrade_effect(
    user_id: str, user_obj: dict = None, checklist_exp_bonus: float = 1.0
) -> dict[str, float]:
    """
    Returns combined upgrade-derived modifiers for a user.
    does not fetch from DB.
    """

    from systems.game.raritylist import RARITIES

    effects = {
        "luck_bonus": 0.0,
        "exp_bonus": 1.0,
        "multi_roll": 0,
        "clover_bonus": 0.0,
        "clover_chance": 0.10,
        "clover_every": 10,
        "lucky_roll_active": False,
        "autoroll_unlocked": False,
        "refinery_tier": 0,
        "refinery_slots": 0,
        "forge_tier": 0,
        "fuel_drop_chance": 0.15,
        "fuel_drop_yield": 1,
        "manual_clover_mult": 1.0,
        "autoroll_tank_seconds": get_autoroll_tank_seconds(0),
        "pit_yield_mult": 1.0,
    }

    user = user_obj
    if not user:
        return effects

    effects["exp_bonus"] *= checklist_exp_bonus

    upgrades = user.get("upgrades", {})

    luck_upgs = upgrades.get("luck", {})
    for key, tier in luck_upgs.items():
        if not tier:
            continue
        tier = int(tier)

        if key == "exp_luck" and key in LUCK_UPGRADES:
            rarity_names = [r[0] for r in RARITIES]
            best = user.get("highscore", rarity_names[0] if rarity_names else None)
            try:
                idx = rarity_names.index(best)
            except Exception:
                idx = 0
            exponent = 0.2 * tier
            try:
                base = max(0.0, math.log(idx + 2))
                multiplier = base**exponent if base > 0 else 1.0
            except Exception:
                multiplier = 1.0
            effects["exp_bonus"] *= multiplier

        elif key in LUCK_UPGRADES:
            defn = LUCK_UPGRADES[key]

            if "effect_per_tier" in defn:
                effects["luck_bonus"] += defn["effect_per_tier"] * tier

            elif "effect" in defn and callable(defn["effect"]):
                try:
                    res = defn["effect"](tier, user)
                    if isinstance(res, dict):
                        effects["luck_bonus"] += res.get("luck_bonus", 0.0)
                        if "exp_bonus" in res:
                            effects["exp_bonus"] *= res["exp_bonus"]
                        effects["multi_roll"] += res.get("multi_roll", 0)
                        effects["clover_bonus"] += res.get("clover_bonus", 0.0)
                except Exception as e:
                    print(f"Error calculating luck upgrade {key}: {e}")

    roll_upgs = upgrades.get("roll", {})
    for key, tier in roll_upgs.items():
        if not tier:
            continue
        tier = int(tier)
        if key in ROLL_UPGRADES:
            defn = ROLL_UPGRADES[key]
            if key == "multi_roll":
                if "effect" in defn and callable(defn["effect"]):
                    res = defn["effect"](tier, user)
                    effects["multi_roll"] += int(res.get("multi_roll", 0))
                else:
                    effects["multi_roll"] += tier
            elif key == "lucky_roll":
                if "effect" in defn and callable(defn["effect"]):
                    res = defn["effect"](tier, user)
                    if res.get("lucky_roll"):
                        effects["lucky_roll_active"] = True
            elif key == "autoroll_unlock":
                if "effect" in defn and callable(defn["effect"]):
                    res = defn["effect"](tier, user)
                    if res.get("autoroll_unlocked"):
                        effects["autoroll_unlocked"] = True

    clover_upgs = upgrades.get("clover", {})
    for key, tier in clover_upgs.items():
        if not tier:
            continue
        tier = int(tier)
        if key in CLOVER_UPGRADES:
            defn = CLOVER_UPGRADES[key]
            if "effect" in defn and callable(defn["effect"]):
                res = defn["effect"](tier, user)
                if isinstance(res, dict):
                    effects["luck_bonus"] += res.get("luck_bonus", 0.0)
                    effects["exp_bonus"] *= res.get("exp_bonus", 1.0)
                    effects["multi_roll"] += res.get("multi_roll", 0)
                    effects["clover_bonus"] += res.get("clover_bonus", 0.0)
                    if "clover_chance" in res:
                        effects["clover_chance"] = res["clover_chance"]
                    if "clover_every" in res:
                        effects["clover_every"] = res["clover_every"]

    industry_upgs = upgrades.get("industry", {})
    for key, tier in industry_upgs.items():
        if not tier:
            continue
        tier = int(tier)
        if key in INDUSTRY_UPGRADES:
            defn = INDUSTRY_UPGRADES[key]
            if "effect" in defn and callable(defn["effect"]):
                res = defn["effect"](tier, user)
                if isinstance(res, dict):
                    effects["luck_bonus"] += res.get("luck_bonus", 0.0)
                    effects["exp_bonus"] *= res.get("exp_bonus", 1.0)
                    for direct_key in (
                        "refinery_tier",
                        "refinery_slots",
                        "forge_tier",
                        "fuel_drop_chance",
                        "fuel_drop_yield",
                        "manual_clover_mult",
                        "autoroll_tank_seconds",
                        "pit_yield_mult",
                    ):
                        if direct_key in res:
                            effects[direct_key] = res[direct_key]

    if effects["lucky_roll_active"]:
        base_luck = float(user.get("luck_multi", 1.0))
        current_luck = (base_luck + effects["luck_bonus"]) * effects["exp_bonus"]

        if current_luck > 1:
            try:
                extra_rolls = math.floor(math.log10(current_luck) * 1.25)
                effects["multi_roll"] += int(extra_rolls)
            except ValueError:
                pass

    return effects


__all__ = [
    "UPGRADE_CATEGORIES",
    "get_upgrade_effect",
    "LUCK_UPGRADES",
    "INDUSTRY_UPGRADES",
    "get_pit_luck_divisor",
    "get_pit_luck_multiplier",
    "calculate_pit_luck_gain",
    "get_refinery_slots",
    "get_autoroll_tank_seconds",
]
