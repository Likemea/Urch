# tests/game/test_industry.py
"""Tests for Compound Refinery, Thermal Forge, Autoroll Clover Fuel tank, drops, and v1.6 migration."""

from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from systems.bot.commands.autoroll import AutorollCommand, AutorollView
from systems.bot.commands.forge import ForgeCommand
from systems.bot.commands.refinery import RefineryCommand
from systems.game import industry, utils
from systems.game.raritylist import RARITIES
from systems.game.refineryrecipes import (
    CLOVER_FUEL_SPECS,
    FORGE_RECIPES,
    ITEM_DATA,
    REFINERY_FUEL_TIERS,
    REFINERY_RECIPES,
)
from systems.game.upgrades import UPGRADE_CATEGORIES, get_upgrade_effect

VALID_RARITY_IDS = {r[2] for r in RARITIES}
VALID_CURRENCY_IDS = set(ITEM_DATA.keys()) | {"clovers"}


def test_raritylist_monotonic_order():
    """Verify RARITIES is sorted in non-decreasing 1/p order (including binary_2)."""
    one_ins = [1.0 / r[1] for r in RARITIES]
    for idx in range(1, len(one_ins)):
        assert one_ins[idx] >= one_ins[idx - 1], (
            f"Out-of-order rarity at index {idx}: {RARITIES[idx][2]} ({one_ins[idx]}) < "
            f"{RARITIES[idx - 1][2]} ({one_ins[idx - 1]})"
        )


def test_all_industrial_recipes_and_upgrades_reference_valid_items():
    for rid, recipe in REFINERY_RECIPES.items():
        assert recipe["min_fuel_tier"] in REFINERY_FUEL_TIERS
        assert recipe["base_time"] > 0
        for key, qty in {**recipe["input"], **recipe["output"]}.items():
            assert qty > 0
            assert key in VALID_RARITY_IDS or key in VALID_CURRENCY_IDS, (
                f"Refinery recipe {rid} references unknown item '{key}'"
            )

    for rid, recipe in FORGE_RECIPES.items():
        assert recipe["base_time"] > 0
        for key, qty in {**recipe["input"], **recipe["output"]}.items():
            assert qty > 0
            assert key in VALID_RARITY_IDS or key in VALID_CURRENCY_IDS, (
                f"Forge recipe {rid} references unknown item '{key}'"
            )

    for cat, upgs in UPGRADE_CATEGORIES.items():
        for upg_key, defn in upgs.items():
            for tier, reqs in defn["requirements"].items():
                for key, qty in reqs.items():
                    assert qty > 0
                    assert key in VALID_RARITY_IDS or key in VALID_CURRENCY_IDS, (
                        f"Upgrade {cat}.{upg_key} T{tier} references unknown item '{key}'"
                    )


def test_refinery_speed_and_fuel_math():
    # Cast Iron: base_time=180s, min_fuel_tier=1
    b1 = industry.calc_refinery_batch("cast_iron_recipe", qty=2, fuel_tier=1)
    assert b1["speed_mult"] == 1.0
    assert b1["total_seconds"] == pytest.approx(360.0)
    assert b1["fuel_cost"] == 6

    # Using T3 fuel (+2 tiers past min) => 4x speed => 90s total => ceil(90/60) = 2 fuel
    b3 = industry.calc_refinery_batch("cast_iron_recipe", qty=2, fuel_tier=3)
    assert b3["speed_mult"] == 4.0
    assert b3["unit_seconds"] == pytest.approx(45.0)
    assert b3["total_seconds"] == pytest.approx(90.0)
    assert b3["fuel_cost"] == 2


def test_forge_speed_scaling_formula():
    # T2 fuel in T1 forge = +0% (1.0x), T2 forge = +50% (1.5x), T3 forge = +100% (2.0x)
    f1 = industry.calc_forge_batch("forge_fuel_t2", qty=1, forge_tier=1)
    f2 = industry.calc_forge_batch("forge_fuel_t2", qty=1, forge_tier=2)
    f3 = industry.calc_forge_batch("forge_fuel_t2", qty=1, forge_tier=3)
    assert f1["speed_mult"] == pytest.approx(1.0)
    assert f2["speed_mult"] == pytest.approx(1.5)
    assert f3["speed_mult"] == pytest.approx(2.0)
    assert f1["total_seconds"] == pytest.approx(120.0)
    assert f2["total_seconds"] == pytest.approx(80.0)
    assert f3["total_seconds"] == pytest.approx(60.0)


@pytest.mark.asyncio
async def test_refinery_start_claim_and_partial_cancel(fresh_db, monkeypatch):
    monkeypatch.setattr(utils, "db", fresh_db)
    monkeypatch.setattr(industry, "db", fresh_db)

    uid = "ref_worker"
    await fresh_db.ensure_user(uid)
    steel_name, _ = utils.resolve_item_key("steel")
    coal_name, _ = utils.resolve_item_key("coal")

    user = await fresh_db.get_user_data(uid)
    user["upgrades"]["industry"] = {"refinery_tier": 1}
    user["inventory"] = {steel_name: 20, coal_name: 10}
    user["currencies"] = {"ref_fuel_t1": 25}
    await fresh_db.save_user_data(uid, user)

    t0 = 1_700_000_000.0
    # Start 4x cast_iron_recipe: 4 * 180s = 720s => 12 fuel, 8 steel, 4 coal
    ok, msg = await industry.start_refinery_job(uid, "cast_iron_recipe", qty=4, fuel_tier=1, now=t0)
    assert ok, msg

    # Slot 1/1 is now full
    ok_busy, _ = await industry.start_refinery_job(
        uid, "cast_iron_recipe", qty=1, fuel_tier=1, now=t0
    )
    assert not ok_busy

    after_start = await fresh_db.get_user_data(uid)
    assert after_start["inventory"][steel_name] == 12
    assert after_start["inventory"][coal_name] == 6
    assert after_start["currencies"]["ref_fuel_t1"] == 13

    # Cancel at t0 + 200s: 1 unit completed (180s), 3 unstarted, ceil(200/60)=4 fuel burned => 8 fuel refunded
    jobs = await fresh_db.get_industrial_jobs(uid, machine="refinery")
    assert len(jobs) == 1
    ok_cancel, _, delivered, refunded = await industry.cancel_industrial_job(
        uid, jobs[0]["id"], now=t0 + 200.0
    )
    assert ok_cancel
    assert delivered == {"cast_iron": 2}
    assert refunded["steel"] == 6
    assert refunded["coal"] == 3
    assert refunded["ref_fuel_t1"] == 8

    after_cancel = await fresh_db.get_user_data(uid)
    assert after_cancel["currencies"]["cast_iron"] == 2
    assert after_cancel["currencies"]["ref_fuel_t1"] == 21
    assert after_cancel["inventory"][steel_name] == 18
    assert after_cancel["inventory"][coal_name] == 9

    # Start a 1x job and claim after completion
    ok2, _ = await industry.start_refinery_job(uid, "cast_iron_recipe", qty=1, fuel_tier=1, now=t0)
    assert ok2
    jobs2 = await fresh_db.get_industrial_jobs(uid, machine="refinery")
    ok_early, _, _ = await industry.claim_industrial_job(uid, jobs2[0]["id"], now=t0 + 60.0)
    assert not ok_early

    claimed_n, outputs = await industry.claim_all_ready_jobs(uid, "refinery", now=t0 + 200.0)
    assert claimed_n == 1
    assert outputs == {"cast_iron": 2}
    assert await utils.currency_count(uid, "cast_iron") == 4


@pytest.mark.asyncio
async def test_forge_start_and_claim(fresh_db, monkeypatch):
    monkeypatch.setattr(utils, "db", fresh_db)
    monkeypatch.setattr(industry, "db", fresh_db)

    uid = "forge_worker"
    await fresh_db.ensure_user(uid)
    coal_name, _ = utils.resolve_item_key("coal")
    charge_name, _ = utils.resolve_item_key("charge")

    user = await fresh_db.get_user_data(uid)
    user["upgrades"]["industry"] = {"forge_tier": 2}
    user["inventory"] = {coal_name: 10, charge_name: 5}
    user["currencies"] = {"ref_fuel_t1": 20}
    await fresh_db.save_user_data(uid, user)

    t0 = 1_700_000_000.0
    # T2 diesel in T2 forge => +50% speed => 120 / 1.5 = 80s per unit => 2 units = 160s
    ok, _ = await industry.start_forge_job(uid, "forge_fuel_t2", qty=2, now=t0)
    assert ok

    claimed_early, _ = await industry.claim_all_ready_jobs(uid, "forge", now=t0 + 100.0)
    assert claimed_early == 0

    claimed_done, outputs = await industry.claim_all_ready_jobs(uid, "forge", now=t0 + 160.0)
    assert claimed_done == 1
    assert outputs == {"ref_fuel_t2": 4}
    assert await utils.currency_count(uid, "ref_fuel_t2") == 4


@pytest.mark.asyncio
async def test_autoroll_fuel_tank_burn_depleted_and_no_clovers(fresh_db, monkeypatch):
    monkeypatch.setattr(utils, "db", fresh_db)
    monkeypatch.setattr(industry, "db", fresh_db)

    uid = "ar_fuel_user"
    await fresh_db.ensure_user(uid)
    user = await fresh_db.get_user_data(uid)
    user["luck_multi"] = 50000.0  # >10K clover threshold
    user["upgrades"]["industry"] = {"refinery_tier": 1}
    user["currencies"] = {"cfuel_mk1": 3, "cfuel_mk2": 2}
    await fresh_db.save_user_data(uid, user)

    # Load 1x Mk.I (600s)
    ok, _ = await industry.load_autoroll_fuel(uid, "cfuel_mk1", 1)
    assert ok
    # Cannot mix different Mk fuel while non-empty
    ok_mix, _ = await industry.load_autoroll_fuel(uid, "cfuel_mk2", 1)
    assert not ok_mix

    # Set remaining seconds to 15s (burned=585s) so 2 ticks empty it and emit 1x depleted fuel
    await fresh_db.update_autoroll_fuel(uid, "cfuel_mk1", 15.0, 585.0, autoroll_active=True)

    with patch("random.random", return_value=0.0):
        await utils.process_autorolls([uid])
        mid = await fresh_db.get_user_data(uid)
        assert mid["autoroll_active"] == 1
        assert mid["autoroll_fuel_seconds"] == pytest.approx(5.0)
        # Autoroll must NEVER award clovers or crude oil
        assert mid["currencies"].get("clovers", 0) == 0
        assert mid["currencies"].get("ref_fuel_t1", 0) == 0

        # Second tick finishes tank, pauses autoroll, and emits 1x cfuel_mk1_depleted
        await utils.process_autorolls([uid])
        end = await fresh_db.get_user_data(uid)
        assert end["autoroll_active"] == 0
        assert end["autoroll_fuel_seconds"] == pytest.approx(0.0)
        assert end["currencies"].get("cfuel_mk1_depleted") == 1
        assert end["currencies"].get("clovers", 0) == 0
        assert end["currencies"].get("ref_fuel_t1", 0) == 0

    # Unfueled autoroll pauses cleanly without adding rolls
    prev_rolls = end["roll_count"]
    await fresh_db.set_autoroll_status(uid, True)
    await utils.process_autorolls([uid])
    after_empty = await fresh_db.get_user_data(uid)
    assert after_empty["autoroll_active"] == 0
    assert after_empty["roll_count"] == prev_rolls


@pytest.mark.asyncio
async def test_autoroll_drain_refunds_whole_units(fresh_db, monkeypatch):
    monkeypatch.setattr(utils, "db", fresh_db)
    monkeypatch.setattr(industry, "db", fresh_db)

    uid = "ar_drain_user"
    await fresh_db.ensure_user(uid)
    await utils.currency_add(uid, "cfuel_mk1", 3)
    ok, _ = await industry.load_autoroll_fuel(uid, "cfuel_mk1", 3)
    assert ok
    # Burn 200s -> 1600s left -> 2 whole 600s units returned on drain
    await fresh_db.update_autoroll_fuel(uid, "cfuel_mk1", 1600.0, 200.0, autoroll_active=True)

    ok_d, _, returned = await industry.drain_autoroll_fuel(uid)
    assert ok_d
    assert returned == 2
    after = await fresh_db.get_user_data(uid)
    assert after["autoroll_active"] == 0
    assert after["autoroll_fuel_seconds"] == 0.0
    assert after["currencies"]["cfuel_mk1"] == 2


@pytest.mark.asyncio
async def test_manual_roll_crude_oil_and_clover_press(fresh_db, monkeypatch):
    monkeypatch.setattr(utils, "db", fresh_db)

    uid = "manual_drop_user"
    await fresh_db.ensure_user(uid)
    user = await fresh_db.get_user_data(uid)
    user["luck_multi"] = 20000.0
    await fresh_db.save_user_data(uid, user)

    # Without Refinery T1, no Crude Oil drops
    with patch("random.random", return_value=0.0):
        res_locked = await utils.update_user_data(uid, ["Common"] * 3, action="keep")
    assert res_locked["last_earned_fuel"] == 0
    assert res_locked["currencies"].get("ref_fuel_t1", 0) == 0

    # Unlock Refinery T1 + Fuel Extractor T5 (+1 yield -> 2/drop) + Clover Press T2 (2.0x manual clovers)
    user = await fresh_db.get_user_data(uid)
    user["upgrades"]["industry"] = {
        "refinery_tier": 1,
        "fuel_extractor": 5,
        "clover_harvester": 2,
    }
    await fresh_db.save_user_data(uid, user)

    with patch("random.random", return_value=0.0):
        res_open = await utils.update_user_data(
            uid, ["Common"] * 2, action="keep", clover_mult=1.0, fuel_mult=2.0
        )
    # 2 rolls * 2 base yield * 2.0 fuel_mult = 8 Crude Oil
    assert res_open["last_earned_fuel"] == 8
    assert res_open["currencies"]["ref_fuel_t1"] == 8
    # 2 rolls * 2.0 manual_clover_mult = 4 Clovers
    assert res_open["last_earned_clovers"] == 4


@pytest.mark.asyncio
async def test_industrial_commands_and_owner_rejection(fresh_db, monkeypatch):
    monkeypatch.setattr(utils, "db", fresh_db)
    monkeypatch.setattr(industry, "db", fresh_db)

    bot = MagicMock()
    ref_cog = RefineryCommand(bot)
    forge_cog = ForgeCommand(bot)
    ar_cog = AutorollCommand(bot)

    uid = 555123
    await fresh_db.ensure_user(str(uid))

    # Locked states return clean ephemeral messages
    inter = MagicMock(spec=discord.Interaction)
    inter.user = MagicMock()
    inter.user.id = uid
    inter.response.send_message = AsyncMock()

    await ref_cog.refinery.callback(ref_cog, inter)
    assert inter.response.send_message.call_args.kwargs.get("ephemeral") is True

    inter.response.send_message.reset_mock()
    await forge_cog.forge.callback(forge_cog, inter)
    assert inter.response.send_message.call_args.kwargs.get("ephemeral") is True

    # Unlock all three and test views + owner rejection standard
    user = await fresh_db.get_user_data(str(uid))
    user["upgrades"]["industry"] = {"refinery_tier": 1, "forge_tier": 1}
    user["upgrades"]["roll"] = {"autoroll_unlock": 1}
    await fresh_db.save_user_data(str(uid), user)

    inter.response.send_message.reset_mock()
    await ref_cog.refinery.callback(ref_cog, inter)
    ref_view = inter.response.send_message.call_args.kwargs["view"]
    assert inter.response.send_message.call_args.kwargs["embed"].title == "🏭 Compound Refinery"

    inter.response.send_message.reset_mock()
    await forge_cog.forge.callback(forge_cog, inter)
    assert inter.response.send_message.call_args.kwargs["embed"].title == "🔥 Thermal Forge"

    inter.response.send_message.reset_mock()
    await ar_cog.autoroll.callback(ar_cog, inter)
    ar_view: AutorollView = inter.response.send_message.call_args.kwargs["view"]
    assert inter.response.send_message.call_args.kwargs["embed"].title == "⚙️ Autoroll"

    # Non-owner rejection matches Anti-Slop standard
    other = MagicMock(spec=discord.Interaction)
    other.user = MagicMock()
    other.user.id = 999999
    other.response.send_message = AsyncMock()
    await ref_view.on_refresh(other)
    assert other.response.send_message.call_args.args[0] == "This isn't your menu."

    other.response.send_message.reset_mock()
    await ar_view.on_toggle(other)
    assert other.response.send_message.call_args.args[0] == "This isn't your menu."

    # Verify all Clover Fuel specs resolve to valid depleted IDs
    for fid, spec in CLOVER_FUEL_SPECS.items():
        assert fid in ITEM_DATA
        assert spec["depleted_id"] in ITEM_DATA

    # Verify industry upgrade effects compute cleanly
    eff = get_upgrade_effect(
        str(uid),
        user_obj={
            "upgrades": {
                "industry": {
                    "refinery_tier": 7,
                    "forge_tier": 6,
                    "industrial_luck": 4,
                    "autoroll_tank": 6,
                    "pit_smelter": 4,
                }
            }
        },
    )
    assert eff["refinery_slots"] == 4
    assert eff["forge_tier"] == 6
    assert eff["exp_bonus"] == pytest.approx(16.0)
    assert eff["autoroll_tank_seconds"] == 24 * 3600
    assert eff["pit_yield_mult"] == pytest.approx(2.0)


def test_max_batch_and_load_calculators():
    from systems.game.industry import (
        calc_max_autoroll_load,
        calc_max_forge_qty,
        calc_max_refinery_qty,
    )
    from systems.game.utils import RARITY_ID_TO_NAME

    # cast_iron_recipe: 2x steel + 1x coal, base_time=180s (3 T1 fuel per batch)
    user = {
        "inventory": {RARITY_ID_TO_NAME["steel"]: 10, RARITY_ID_TO_NAME["coal"]: 10},
        "currencies": {"ref_fuel_t1": 7, "ref_fuel_t2": 4},
    }
    # 7 T1 fuel -> floor(7 / 3) = 2 batches (6 fuel), 3rd batch needs 9 fuel
    assert calc_max_refinery_qty("cast_iron_recipe", 1, user) == 2
    # With T2 fuel (2x speed = 90s/batch): 4 fuel covers 240s -> 2 batches (180s = 3 fuel), 3 batches = 270s (5 fuel)
    assert calc_max_refinery_qty("cast_iron_recipe", 2, user) == 2

    # forge_fuel_t2: 4x ref_fuel_t1 + 2x coal + 1x charge
    forge_user = {
        "inventory": {RARITY_ID_TO_NAME["coal"]: 10, RARITY_ID_TO_NAME["charge"]: 3},
        "currencies": {"ref_fuel_t1": 9},
    }
    assert calc_max_forge_qty("forge_fuel_t2", forge_user) == 2

    # Autoroll load calculator handles float-drift epsilon and mismatched fuel types
    ar_user = {
        "currencies": {"cfuel_mk1": 10, "cfuel_mk2": 5},
        "autoroll_fuel_type": "cfuel_mk1",
        "autoroll_fuel_seconds": 1200.0000001,
    }
    assert calc_max_autoroll_load("cfuel_mk1", ar_user, tank_cap=3600.0) == 4
    assert calc_max_autoroll_load("cfuel_mk2", ar_user, tank_cap=3600.0) == 0


@pytest.mark.asyncio
async def test_cfuel_mk6_reenrich_and_v161_ui_behaviors(fresh_db, monkeypatch):
    import time

    from systems.bot.commands.autoroll import AutorollView
    from systems.bot.commands.forge import ForgeView
    from systems.bot.commands.refinery import RefineryView
    from systems.game.industry import start_refinery_job
    from systems.game.utils import RARITY_ID_TO_NAME

    monkeypatch.setattr(utils, "db", fresh_db)
    monkeypatch.setattr(industry, "db", fresh_db)

    uid = "v161_user"
    await fresh_db.ensure_user(uid)
    user = await fresh_db.get_user_data(uid)
    user["upgrades"]["industry"] = {"refinery_tier": 7, "forge_tier": 1}
    user["currencies"].update(
        {"clovers": 200, "cfuel_mk6_depleted": 10, "ref_fuel_t7": 20, "cfuel_mk1": 5}
    )
    user["inventory"][RARITY_ID_TO_NAME["radium"]] = 5
    await fresh_db.save_user_data(uid, user)

    now_ts = time.time()
    ok, msg = await start_refinery_job(uid, "cfuel_mk6_reenrich", qty=1, fuel_tier=7, now=now_ts)
    assert ok, msg
    jobs = await fresh_db.get_industrial_jobs(uid, machine="refinery")
    assert len(jobs) == 1

    # Running job renders live Discord relative timestamp and enables Cancel
    ref_view = RefineryView(uid, await fresh_db.get_user_data(uid), jobs, refinery_tier=7)
    embed = await ref_view.format_embed()
    assert f"<t:{int(jobs[0]['ends_at'])}:R>" in embed.fields[0].value
    cancel_btn = next(c for c in ref_view.children if getattr(c, "label", "") == "🛑 Cancel")
    assert not cancel_btn.disabled

    # Once job is finished, Cancel is disabled on both RefineryView and ForgeView
    done_job = dict(jobs[0], ends_at=1.0)
    done_ref_view = RefineryView(
        uid, await fresh_db.get_user_data(uid), [done_job], refinery_tier=7
    )
    done_cancel_btn = next(
        c for c in done_ref_view.children if getattr(c, "label", "") == "🛑 Cancel"
    )
    assert done_cancel_btn.disabled

    done_forge_view = ForgeView(
        uid,
        await fresh_db.get_user_data(uid),
        [dict(done_job, machine="forge", recipe_id="forge_fuel_t2")],
        forge_tier=1,
    )
    forge_cancel_btn = next(
        c for c in done_forge_view.children if getattr(c, "label", "") == "🛑 Cancel"
    )
    assert forge_cancel_btn.disabled

    # AutorollView has bounded timeout (no unbounded memory leak)
    ar_view = AutorollView(uid, MagicMock(), user_data=await fresh_db.get_user_data(uid))
    assert ar_view.timeout == 240
