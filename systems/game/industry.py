# systems/game/industry.py
"""Compound Refinery, Thermal Forge, and Autoroll Fuel Tank logic."""

from __future__ import annotations

import math
import time
from typing import Any

from systems.core.database import db
from systems.game.refineryrecipes import (
    CLOVER_FUEL_SPECS,
    FORGE_RECIPES,
    REFINERY_FUEL_TIERS,
    REFINERY_RECIPES,
    get_item_display_name,
)
from systems.game.upgrades import get_autoroll_tank_seconds, get_refinery_slots
from systems.game.utils import (
    consume_requirements,
    currency_add,
    currency_count,
    currency_remove,
    ensure_user,
    get_upgrade_effect,
    has_requirements,
    resolve_item_key,
)

AUTOROLL_TICK_SECONDS = 10.0
MAX_BATCH_QTY = 10000


def format_duration(seconds: float) -> str:
    """Formats seconds into a compact human string (e.g. '2h 15m', '4m 30s', '45s')."""
    secs = max(0, int(math.ceil(seconds)))
    if secs < 60:
        return f"{secs}s"
    mins, rem_s = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem_s}s" if rem_s else f"{mins}m"
    hours, rem_m = divmod(mins, 60)
    if hours < 24:
        return f"{hours}h {rem_m}m" if rem_m else f"{hours}h"
    days, rem_h = divmod(hours, 24)
    return f"{days}d {rem_h}h" if rem_h else f"{days}d"


def get_forge_slots(forge_tier: int) -> int:
    return 1 if int(forge_tier) >= 1 else 0


def calc_refinery_batch(recipe_id: str, qty: int, fuel_tier: int) -> dict[str, Any]:
    recipe = REFINERY_RECIPES[recipe_id]
    min_fuel = int(recipe["min_fuel_tier"])
    if fuel_tier < min_fuel or fuel_tier not in REFINERY_FUEL_TIERS:
        raise ValueError(f"Fuel tier T{fuel_tier} below minimum T{min_fuel}")
    if qty < 1:
        raise ValueError("Quantity must be at least 1")

    speed_mult = float(2 ** (fuel_tier - min_fuel))
    unit_seconds = float(recipe["base_time"]) / speed_mult
    total_seconds = unit_seconds * qty
    fuel_cost = max(1, int(math.ceil(total_seconds / 60.0)))
    fuel_id = REFINERY_FUEL_TIERS[fuel_tier]["id"]

    inputs = {k: int(v) * qty for k, v in recipe["input"].items()}
    outputs = {k: int(v) * qty for k, v in recipe["output"].items()}
    return {
        "recipe_id": recipe_id,
        "qty": qty,
        "fuel_tier": fuel_tier,
        "fuel_id": fuel_id,
        "fuel_cost": fuel_cost,
        "speed_mult": speed_mult,
        "unit_seconds": unit_seconds,
        "total_seconds": total_seconds,
        "inputs": inputs,
        "outputs": outputs,
    }


def calc_forge_batch(recipe_id: str, qty: int, forge_tier: int) -> dict[str, Any]:
    recipe = FORGE_RECIPES[recipe_id]
    min_forge = int(recipe["min_forge_tier"])
    if forge_tier < min_forge:
        raise ValueError(f"Requires Thermal Forge Tier {min_forge}")
    if qty < 1:
        raise ValueError("Quantity must be at least 1")

    speed_mult = 1.0 + 0.5 * (forge_tier - min_forge)
    unit_seconds = float(recipe["base_time"]) / speed_mult
    total_seconds = unit_seconds * qty
    inputs = {k: int(v) * qty for k, v in recipe["input"].items()}
    outputs = {k: int(v) * qty for k, v in recipe["output"].items()}
    return {
        "recipe_id": recipe_id,
        "qty": qty,
        "forge_tier": forge_tier,
        "speed_mult": speed_mult,
        "unit_seconds": unit_seconds,
        "total_seconds": total_seconds,
        "inputs": inputs,
        "outputs": outputs,
    }


def _user_item_count(user: dict[str, Any], item_key: str) -> int:
    db_key, category = resolve_item_key(item_key)
    bucket = user.get("currencies") if category == "currency" else user.get("inventory")
    return int((bucket or {}).get(db_key, 0))


def calc_max_refinery_qty(
    recipe_id: str,
    fuel_tier: int,
    user: dict[str, Any],
    max_cap: int = MAX_BATCH_QTY,
) -> int:
    """Computes the maximum affordable batch count for a refinery recipe (materials + fuel)."""
    recipe = REFINERY_RECIPES.get(recipe_id)
    if not recipe or fuel_tier not in REFINERY_FUEL_TIERS:
        return 0
    min_fuel = int(recipe["min_fuel_tier"])
    if fuel_tier < min_fuel:
        return 0

    fuel_id = REFINERY_FUEL_TIERS[fuel_tier]["id"]
    speed_mult = float(2 ** (fuel_tier - min_fuel))
    unit_seconds = float(recipe["base_time"]) / speed_mult

    mat_cap = max_cap
    for item_key, per_unit in recipe["input"].items():
        if per_unit > 0:
            mat_cap = min(mat_cap, _user_item_count(user, item_key) // int(per_unit))
    if mat_cap <= 0:
        return 0

    fuel_owned = _user_item_count(user, fuel_id)
    if fuel_owned < 1:
        return 0

    # Binary search handles nonlinear ceil(unit_seconds * qty / 60) and recipes that also consume fuel_id.
    fuel_as_input = int(recipe["input"].get(fuel_id, 0))
    lo, hi = 0, mat_cap
    while lo < hi:
        mid = (lo + hi + 1) // 2
        fuel_needed = max(1, int(math.ceil((unit_seconds * mid) / 60.0))) + (fuel_as_input * mid)
        if fuel_needed <= fuel_owned:
            lo = mid
        else:
            hi = mid - 1
    return lo


def calc_max_forge_qty(
    recipe_id: str,
    user: dict[str, Any],
    max_cap: int = MAX_BATCH_QTY,
) -> int:
    """Computes the maximum affordable batch count for a forge recipe."""
    recipe = FORGE_RECIPES.get(recipe_id)
    if not recipe:
        return 0
    limit = max_cap
    for item_key, per_unit in recipe["input"].items():
        if per_unit > 0:
            limit = min(limit, _user_item_count(user, item_key) // int(per_unit))
    return max(0, limit)


def calc_max_autoroll_load(
    fuel_id: str,
    user: dict[str, Any],
    tank_cap: float,
) -> int:
    """Computes how many units of `fuel_id` can currently be loaded into the autoroll tank."""
    spec = CLOVER_FUEL_SPECS.get(fuel_id)
    if not spec:
        return 0
    current_type = user.get("autoroll_fuel_type")
    current_secs = float(user.get("autoroll_fuel_seconds") or 0.0)
    if current_secs > 0 and current_type and current_type != fuel_id:
        return 0
    unit_secs = float(spec["duration_seconds"])
    room_secs = max(0.0, float(tank_cap) - current_secs)
    max_fit = int((room_secs + 1e-6) // unit_secs)
    if max_fit < 1:
        return 0
    owned = _user_item_count(user, fuel_id)
    return min(owned, max_fit)


def calc_job_progress(job: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    if now is None:
        now = time.time()
    qty = int(job["qty"])
    started_at = float(job["started_at"])
    ends_at = float(job["ends_at"])
    unit_seconds = float(job["unit_seconds"])
    fuel_cost = int(job.get("fuel_cost") or 0)

    elapsed = max(0.0, now - started_at)
    remaining = max(0.0, ends_at - now)
    is_done = now >= ends_at
    if is_done or unit_seconds <= 0:
        completed_units = qty
    else:
        completed_units = min(qty, int(elapsed // unit_seconds))
    unstarted_units = max(0, qty - completed_units)

    if fuel_cost <= 0:
        fuel_burned = 0
        fuel_refund = 0
    elif is_done or completed_units >= qty:
        fuel_burned = fuel_cost
        fuel_refund = 0
    else:
        # At least 1 fuel is committed on job start so players cannot free-start and cancel.
        fuel_burned = min(fuel_cost, max(1, int(math.ceil(elapsed / 60.0))))
        fuel_refund = max(0, fuel_cost - fuel_burned)

    return {
        "elapsed": elapsed,
        "remaining": remaining,
        "completed_units": completed_units,
        "unstarted_units": unstarted_units,
        "is_done": is_done,
        "fuel_burned": fuel_burned,
        "fuel_refund": fuel_refund,
    }


def _find_open_slot(jobs: list[dict[str, Any]], max_slots: int) -> int | None:
    used = {int(j["slot_idx"]) for j in jobs}
    for slot in range(max_slots):
        if slot not in used:
            return slot
    return None


async def start_refinery_job(
    user_id: str,
    recipe_id: str,
    qty: int,
    fuel_tier: int,
    now: float | None = None,
) -> tuple[bool, str]:
    uid = str(user_id)
    if recipe_id not in REFINERY_RECIPES:
        return False, "Unknown recipe."
    if qty < 1 or qty > 10000:
        return False, "Quantity must be between 1 and 10,000."

    recipe = REFINERY_RECIPES[recipe_id]
    now_ts = time.time() if now is None else float(now)

    async with db.lock_user(uid):
        user = await ensure_user(uid)
        bonuses = await get_upgrade_effect(uid, user_obj=user)
        ref_tier = int(bonuses.get("refinery_tier", 0))
        max_slots = get_refinery_slots(ref_tier)

        if ref_tier < 1:
            return False, "Unlock **Compound Refinery** in `/upgrades` first."
        if ref_tier < int(recipe["refinery_tier"]):
            return False, f"Requires **Refinery Tier {recipe['refinery_tier']}**."
        if fuel_tier < int(recipe["min_fuel_tier"]):
            return False, f"Requires at least **T{recipe['min_fuel_tier']} Fuel**."
        if fuel_tier not in REFINERY_FUEL_TIERS:
            return False, "Invalid fuel tier."

        jobs = await db.get_industrial_jobs(uid, machine="refinery")
        slot_idx = _find_open_slot(jobs, max_slots)
        if slot_idx is None:
            return False, f"All {max_slots} Refinery slot(s) are busy."

        batch = calc_refinery_batch(recipe_id, qty, fuel_tier)
        total_reqs = dict(batch["inputs"])
        total_reqs[batch["fuel_id"]] = total_reqs.get(batch["fuel_id"], 0) + batch["fuel_cost"]

        ok, missing = await has_requirements(uid, total_reqs, user_obj=user)
        if not ok:
            parts = [f"{amt:,}x {get_item_display_name(k)}" for k, amt in missing.items()]
            return False, "Missing materials: " + ", ".join(parts)

        async with db.transaction():
            consumed = await consume_requirements(uid, total_reqs)
            if not consumed:
                return False, "Could not deduct materials."
            await db.create_industrial_job(
                user_id=uid,
                machine="refinery",
                slot_idx=slot_idx,
                recipe_id=recipe_id,
                qty=qty,
                fuel_tier=fuel_tier,
                fuel_cost=batch["fuel_cost"],
                started_at=now_ts,
                ends_at=now_ts + batch["total_seconds"],
                unit_seconds=batch["unit_seconds"],
            )

    speed_str = f"{int(batch['speed_mult'])}x"
    return (
        True,
        f"Started **{qty:,}x {recipe['name']}** in Slot {slot_idx + 1} "
        f"({format_duration(batch['total_seconds'])}, {speed_str} speed, "
        f"{batch['fuel_cost']:,}x {REFINERY_FUEL_TIERS[fuel_tier]['short']}).",
    )


async def start_forge_job(
    user_id: str,
    recipe_id: str,
    qty: int,
    now: float | None = None,
) -> tuple[bool, str]:
    uid = str(user_id)
    if recipe_id not in FORGE_RECIPES:
        return False, "Unknown forge recipe."
    if qty < 1 or qty > 10000:
        return False, "Quantity must be between 1 and 10,000."

    recipe = FORGE_RECIPES[recipe_id]
    now_ts = time.time() if now is None else float(now)

    async with db.lock_user(uid):
        user = await ensure_user(uid)
        bonuses = await get_upgrade_effect(uid, user_obj=user)
        forge_tier = int(bonuses.get("forge_tier", 0))
        max_slots = get_forge_slots(forge_tier)

        if forge_tier < 1:
            return False, "Unlock **Thermal Forge** in `/upgrades` first."
        if forge_tier < int(recipe["min_forge_tier"]):
            return False, f"Requires **Thermal Forge Tier {recipe['min_forge_tier']}**."

        jobs = await db.get_industrial_jobs(uid, machine="forge")
        slot_idx = _find_open_slot(jobs, max_slots)
        if slot_idx is None:
            return False, "Thermal Forge is busy."

        batch = calc_forge_batch(recipe_id, qty, forge_tier)
        ok, missing = await has_requirements(uid, batch["inputs"], user_obj=user)
        if not ok:
            parts = [f"{amt:,}x {get_item_display_name(k)}" for k, amt in missing.items()]
            return False, "Missing materials: " + ", ".join(parts)

        async with db.transaction():
            consumed = await consume_requirements(uid, batch["inputs"])
            if not consumed:
                return False, "Could not deduct materials."
            await db.create_industrial_job(
                user_id=uid,
                machine="forge",
                slot_idx=slot_idx,
                recipe_id=recipe_id,
                qty=qty,
                fuel_tier=0,
                fuel_cost=0,
                started_at=now_ts,
                ends_at=now_ts + batch["total_seconds"],
                unit_seconds=batch["unit_seconds"],
            )

    speed_pct = int(round((batch["speed_mult"] - 1.0) * 100))
    speed_note = f"+{speed_pct}% speed" if speed_pct > 0 else "base speed"
    return (
        True,
        f"Forging **{qty:,}x {recipe['name']}** ({format_duration(batch['total_seconds'])}, {speed_note}).",
    )


def _get_recipe_for_job(job: dict[str, Any]) -> dict[str, Any] | None:
    if job["machine"] == "refinery":
        return REFINERY_RECIPES.get(job["recipe_id"])
    if job["machine"] == "forge":
        return FORGE_RECIPES.get(job["recipe_id"])
    return None


async def claim_industrial_job(
    user_id: str,
    job_id: int,
    now: float | None = None,
) -> tuple[bool, str, dict[str, int]]:
    uid = str(user_id)
    now_ts = time.time() if now is None else float(now)

    async with db.lock_user(uid):
        jobs = await db.get_industrial_jobs(uid)
        job = next((j for j in jobs if int(j["id"]) == int(job_id)), None)
        if not job:
            return False, "Job not found.", {}

        prog = calc_job_progress(job, now=now_ts)
        if not prog["is_done"]:
            return False, f"Still running ({format_duration(prog['remaining'])} left).", {}

        recipe = _get_recipe_for_job(job)
        if not recipe:
            await db.delete_industrial_job(job["id"], uid)
            return False, "Recipe no longer exists.", {}

        qty = int(job["qty"])
        outputs = {k: int(v) * qty for k, v in recipe["output"].items()}

        async with db.transaction():
            deleted = await db.delete_industrial_job(job["id"], uid)
            if not deleted:
                return False, "Job already claimed.", {}
            for item_key, amt in outputs.items():
                await currency_add(uid, item_key, amt)

    summary = ", ".join(f"{amt:,}x {get_item_display_name(k)}" for k, amt in outputs.items())
    return True, f"Claimed {summary}.", outputs


async def claim_all_ready_jobs(
    user_id: str,
    machine: str,
    now: float | None = None,
) -> tuple[int, dict[str, int]]:
    uid = str(user_id)
    now_ts = time.time() if now is None else float(now)
    claimed_count = 0
    total_outputs: dict[str, int] = {}

    async with db.lock_user(uid):
        jobs = await db.get_industrial_jobs(uid, machine=machine)
        ready = [j for j in jobs if calc_job_progress(j, now=now_ts)["is_done"]]
        if not ready:
            return 0, {}

        async with db.transaction():
            for job in ready:
                recipe = _get_recipe_for_job(job)
                deleted = await db.delete_industrial_job(job["id"], uid)
                if not deleted or not recipe:
                    continue
                claimed_count += 1
                qty = int(job["qty"])
                for item_key, per_unit in recipe["output"].items():
                    amt = int(per_unit) * qty
                    await currency_add(uid, item_key, amt)
                    total_outputs[item_key] = total_outputs.get(item_key, 0) + amt

    return claimed_count, total_outputs


async def cancel_industrial_job(
    user_id: str,
    job_id: int,
    now: float | None = None,
) -> tuple[bool, str, dict[str, int], dict[str, int]]:
    """Cancels a job, delivering completed units and refunding unstarted inputs + unburned fuel."""
    uid = str(user_id)
    now_ts = time.time() if now is None else float(now)

    async with db.lock_user(uid):
        jobs = await db.get_industrial_jobs(uid)
        job = next((j for j in jobs if int(j["id"]) == int(job_id)), None)
        if not job:
            return False, "Job not found.", {}, {}

        recipe = _get_recipe_for_job(job)
        if not recipe:
            await db.delete_industrial_job(job["id"], uid)
            return False, "Recipe no longer exists.", {}, {}

        prog = calc_job_progress(job, now=now_ts)
        completed = prog["completed_units"]
        unstarted = prog["unstarted_units"]

        delivered: dict[str, int] = {}
        if completed > 0:
            delivered = {k: int(v) * completed for k, v in recipe["output"].items()}

        refunded: dict[str, int] = {}
        if unstarted > 0:
            refunded = {k: int(v) * unstarted for k, v in recipe["input"].items()}
        if job["machine"] == "refinery" and prog["fuel_refund"] > 0:
            fuel_tier = int(job["fuel_tier"])
            if fuel_tier in REFINERY_FUEL_TIERS:
                fid = REFINERY_FUEL_TIERS[fuel_tier]["id"]
                refunded[fid] = refunded.get(fid, 0) + prog["fuel_refund"]

        async with db.transaction():
            deleted = await db.delete_industrial_job(job["id"], uid)
            if not deleted:
                return False, "Job already finished or cancelled.", {}, {}
            for item_key, amt in delivered.items():
                await currency_add(uid, item_key, amt)
            for item_key, amt in refunded.items():
                await currency_add(uid, item_key, amt)

    parts = []
    if delivered:
        d_str = ", ".join(f"{amt:,}x {get_item_display_name(k)}" for k, amt in delivered.items())
        parts.append(f"Delivered: {d_str}")
    if refunded:
        r_str = ", ".join(f"{amt:,}x {get_item_display_name(k)}" for k, amt in refunded.items())
        parts.append(f"Refunded: {r_str}")
    msg = " • ".join(parts) if parts else "Job cancelled."
    return True, msg, delivered, refunded


# ── Autoroll Fuel Tank ──


async def load_autoroll_fuel(user_id: str, fuel_id: str, amount: int) -> tuple[bool, str]:
    """Loads Clover Fuel into the user's Autoroll Fuel Tank, respecting tank capacity."""
    uid = str(user_id)
    spec = CLOVER_FUEL_SPECS.get(fuel_id)
    if not spec:
        return False, "Invalid Clover Fuel type."
    if amount < 1:
        return False, "Amount must be at least 1."

    async with db.lock_user(uid):
        user = await ensure_user(uid)
        bonuses = await get_upgrade_effect(uid, user_obj=user)
        tank_cap = float(bonuses.get("autoroll_tank_seconds", get_autoroll_tank_seconds(0)))

        current_type = user.get("autoroll_fuel_type")
        current_secs = float(user.get("autoroll_fuel_seconds") or 0.0)
        current_burned = float(user.get("autoroll_fuel_burned") or 0.0)

        if current_secs > 0 and current_type and current_type != fuel_id:
            active_name = CLOVER_FUEL_SPECS.get(current_type, {}).get("short", current_type)
            return (
                False,
                f"Tank already holds **{active_name}** ({format_duration(current_secs)}). Drain it first to switch fuel.",
            )

        unit_secs = float(spec["duration_seconds"])
        room_secs = max(0.0, tank_cap - current_secs)
        max_fit = int((room_secs + 1e-6) // unit_secs)
        if max_fit < 1:
            return (
                False,
                f"Tank is full ({format_duration(current_secs)} / {format_duration(tank_cap)}).",
            )

        load_qty = min(amount, max_fit)
        owned = await currency_count(uid, fuel_id, user_obj=user)
        if owned < load_qty:
            if owned < 1:
                return False, f"You don't have any **{spec['short']}**."
            load_qty = owned

        added_secs = load_qty * unit_secs
        new_secs = min(tank_cap, current_secs + added_secs)
        new_burned = current_burned if current_type == fuel_id else 0.0

        async with db.transaction():
            ok = await currency_remove(uid, fuel_id, load_qty)
            if not ok:
                return False, f"Not enough **{spec['short']}**."
            await db.update_autoroll_fuel(uid, fuel_id, new_secs, new_burned)

    return (
        True,
        f"Loaded **{load_qty:,}x {spec['short']}** (+{format_duration(added_secs)}). "
        f"Tank: {format_duration(new_secs)} / {format_duration(tank_cap)}.",
    )


async def drain_autoroll_fuel(user_id: str) -> tuple[bool, str, int]:
    """Drains the Autoroll tank, refunding unburned whole units and stopping autoroll."""
    uid = str(user_id)
    async with db.lock_user(uid):
        user = await ensure_user(uid)
        fuel_type = user.get("autoroll_fuel_type")
        fuel_secs = float(user.get("autoroll_fuel_seconds") or 0.0)

        if not fuel_type or fuel_secs <= 0:
            await db.update_autoroll_fuel(uid, None, 0.0, 0.0, autoroll_active=False)
            return False, "Fuel tank is already empty.", 0

        spec = CLOVER_FUEL_SPECS.get(fuel_type)
        unit_secs = float(spec["duration_seconds"]) if spec else 600.0
        whole_units = int(fuel_secs // unit_secs)

        async with db.transaction():
            await db.update_autoroll_fuel(uid, None, 0.0, 0.0, autoroll_active=False)
            if whole_units > 0 and spec:
                await currency_add(uid, fuel_type, whole_units)

    label = spec["short"] if spec else fuel_type
    if whole_units > 0:
        return True, f"Drained tank and returned **{whole_units:,}x {label}**.", whole_units
    return True, "Drained remaining partial fuel from tank.", 0


def consume_autoroll_tick_fuel(
    user: dict[str, Any],
    tick_seconds: float = AUTOROLL_TICK_SECONDS,
) -> dict[str, Any]:
    """Computes one autoroll tick's fuel burn, active Mk modifiers, and depleted fuel emitted."""
    fuel_type = user.get("autoroll_fuel_type")
    fuel_secs = float(user.get("autoroll_fuel_seconds") or 0.0)
    fuel_burned = float(user.get("autoroll_fuel_burned") or 0.0)

    spec = CLOVER_FUEL_SPECS.get(fuel_type) if fuel_type else None
    if not spec or fuel_secs <= 0:
        return {
            "has_fuel": False,
            "luck_mult": 1.0,
            "extra_rolls": 0,
            "new_fuel_type": None,
            "new_fuel_seconds": 0.0,
            "new_fuel_burned": 0.0,
            "still_active": False,
            "depleted_diff": {},
        }

    burn = min(fuel_secs, float(tick_seconds))
    new_secs = max(0.0, fuel_secs - burn)
    new_burned = fuel_burned + burn

    unit_secs = float(spec["duration_seconds"])
    depleted_units = int(new_burned // unit_secs)
    if depleted_units > 0:
        new_burned -= depleted_units * unit_secs

    # Emit final depleted unit when the tank hits empty after burning a partial tail.
    if new_secs <= 0.0 and new_burned > 0.0:
        depleted_units += 1
        new_burned = 0.0

    depleted_diff: dict[str, int] = {}
    if depleted_units > 0 and spec.get("depleted_id"):
        depleted_diff[spec["depleted_id"]] = depleted_units

    still_active = new_secs > 0.0
    return {
        "has_fuel": True,
        "luck_mult": float(spec["luck_mult"]),
        "extra_rolls": int(spec["extra_rolls"]),
        "new_fuel_type": fuel_type if still_active else None,
        "new_fuel_seconds": new_secs,
        "new_fuel_burned": new_burned if still_active else 0.0,
        "still_active": still_active,
        "depleted_diff": depleted_diff,
    }
