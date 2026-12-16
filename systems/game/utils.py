# Urch/utils.py
import asyncio
import random
from typing import Dict, List, Optional, Tuple, Union
from collections import Counter
from systems.core.database import db
from datetime import datetime
from systems.game.upgrades import get_upgrade_effect as calc_upgrade_effect
from systems.game.events import (
    CHRISTMAS_RARITY_IDS,
    get_event_luck_multiplier,
    is_christmas_event,
)
from systems.game.raritylist import RARITIES
import discord
from systems.ai.providers import MODELS as MODEL_LIST

LOG_GUILD_ID = 1444003568263630900
LOG_CHANNEL_NAME = "✨🎰・rare-rolls"

RARITY_ID_TO_NAME = {r[2]: r[0] for r in RARITIES}
RARITY_NAME_SET = {r[0] for r in RARITIES}
RARITY_NAMES = [r[0] for r in RARITIES]
RARITY_BASE_PROBS = [r[1] for r in RARITIES]
TOTAL_BASE_PROB = sum(RARITY_BASE_PROBS)
TOTAL_RARITIES = len(RARITIES)
RARITY_RANKS = [idx / max(1, TOTAL_RARITIES - 1) for idx in range(TOTAL_RARITIES)]
RARITY_INDEX_MAP = {r[0]: idx for idx, r in enumerate(RARITIES)}
RARITY_WEIGHT_MAP = {r[0]: r[1] for r in RARITIES}
RARITY_ONE_IN_MAP = {r[0]: (TOTAL_BASE_PROB / r[1]) for r in RARITIES if r[1] > 0}
CHRISTMAS_RARITY_NAMES = frozenset(
    RARITY_ID_TO_NAME[rid] for rid in CHRISTMAS_RARITY_IDS if rid in RARITY_ID_TO_NAME
)

_WEBHOOK_CACHE: Dict[int, discord.Webhook] = {}

LUCK_EXP_MIN = -0.4
LUCK_EXP_MAX = 1.2
LUCK_COMMON_MIN_FLOOR = 0.05


def resolve_item_key(key: str) -> Tuple[str, str]:
    """
    determines if a key is a rarity or currency
    returns (db_key, category_type)
    category_type is 'inventory' or 'currency'
    """
    if key in RARITY_ID_TO_NAME:
        return RARITY_ID_TO_NAME[key], "inventory"

    if key in RARITY_NAME_SET:
        return key, "inventory"

    return key, "currency"


LUCK_GROWTH_PER_ROLL = 0.01
CHECKLIST_BONUS = 0.03
DM_HISTORY_LIMIT = 24
SERVER_HISTORY_LIMIT = 24

DEFAULT_AI_PARAMS = {
    "max_completion_tokens": 16384,
    "temperature": 0.75,
    "top_p": 1,
    "model": "Auto",
    "reasoning": "none",
    "tooling": "Auto",
    "user_persona": "",
    "ai_persona": "",
    "image_model": "Auto",
    "image_aspect_ratio": "Auto",
    "tts_model": "Auto",
    "tts_voice": "Auto",
    "stt_model": "Auto",
}

# --- User Data Functions ---


async def ensure_user(user_id: str) -> Dict[str, any]:
    """ensure user exists and return their data"""
    user = await db.get_user_data(user_id)
    if user is not None:
        return user
    await db.ensure_user(user_id)
    return await db.get_user_data(user_id) or {}


async def get_user_data(user_id: str) -> Dict[str, any]:
    """get user data (for direct access - use ensure_user for creation)"""
    return await db.get_user_data(user_id) or {}


async def save_user_data(user_id: str, data: Dict[str, any]):
    await db.ensure_user(user_id)
    return await db.save_user_data(user_id, data)


async def update_user_data(
    user_id: str,
    new_rarity: Union[str, List[str]],
    action: str = "none",
    clover_mult: Optional[float] = None,
    fuel_mult: Optional[float] = None,
    user_obj: Optional[Dict[str, any]] = None,
) -> Optional[Dict[str, any]]:
    async with db.lock_user(user_id):
        user = user_obj if user_obj is not None else await db.get_user_data(user_id)
        if not user:
            return None

        if isinstance(new_rarity, str):
            rarities_list = [new_rarity]
        else:
            rarities_list = list(new_rarity)

        if not rarities_list:
            return user

        current_high = user.get("highscore")
        current_high_idx = RARITY_INDEX_MAP.get(current_high, -1) if current_high else -1
        highest_idx = current_high_idx
        best_rarity = current_high

        for r in rarities_list:
            idx = RARITY_INDEX_MAP.get(r, -1)
            if idx > highest_idx:
                highest_idx = idx
                best_rarity = r

        highscore_changed = False
        if best_rarity and best_rarity != current_high:
            user["highscore"] = best_rarity
            highscore_changed = True

        if action == "keep":
            inventory = user.setdefault("inventory", {})
            discovered = user.setdefault("discovered", {})

            rarity_counts = Counter(rarities_list)
            inventory_diff = dict(rarity_counts)
            for r, count in rarity_counts.items():
                inventory[r] = inventory.get(r, 0) + count
                discovered[r] = True

            old_roll_count = user.get("roll_count", 0)
            roll_count_inc = len(rarities_list)
            new_roll_count = old_roll_count + roll_count_inc
            user["roll_count"] = new_roll_count

            current_luck = user.get("luck_multi", 1.0)
            new_luck = current_luck + (LUCK_GROWTH_PER_ROLL * roll_count_inc)
            user["luck_multi"] = round(new_luck, 3)

            if new_luck > user.get("max_luck", 1.0):
                user["max_luck"] = round(new_luck, 3)

            bonuses = await get_upgrade_effect(user_id, user_obj=user)
            effective_luck = (new_luck + bonuses["luck_bonus"]) * bonuses["exp_bonus"]

            earned_clovers = 0
            earned_fuel = 0
            currency_diff = {}
            buff_data_cache = None
            if effective_luck >= 10000:
                clover_chance = float(bonuses.get("clover_chance", 0.10))
                triggers = sum(1 for _ in range(roll_count_inc) if random.random() < clover_chance)

                if triggers > 0:
                    if clover_mult is None:
                        try:
                            from systems.game.buffs import evaluate_active_buffs

                            buff_data_cache = await evaluate_active_buffs(
                                user_id, context="manual", user_obj=user
                            )
                            clover_mult = float(buff_data_cache.get("clover_mult", 1.0))
                        except Exception:
                            clover_mult = 1.0

                    extra_bonus = max(
                        0.0,
                        float(bonuses.get("clover_bonus", 0.0))
                        - (1.0 if float(bonuses.get("clover_bonus", 0.0)) >= 1.0 else 0.0),
                    )
                    manual_clover_mult = float(bonuses.get("manual_clover_mult", 1.0))
                    base_multi = float(user.get("clover_multi", 1.0)) + extra_bonus
                    earned_clovers = int(triggers * base_multi * clover_mult * manual_clover_mult)
                    if earned_clovers > 0:
                        currencies = user.setdefault("currencies", {})
                        currencies["clovers"] = currencies.get("clovers", 0) + earned_clovers
                        user["clovers_earned"] = user.get("clovers_earned", 0) + earned_clovers
                        currency_diff["clovers"] = earned_clovers

            if int(bonuses.get("refinery_tier", 0)) >= 1:
                fuel_chance = float(bonuses.get("fuel_drop_chance", 0.15))
                fuel_triggers = sum(
                    1 for _ in range(roll_count_inc) if random.random() < fuel_chance
                )
                if fuel_triggers > 0:
                    if fuel_mult is None:
                        if buff_data_cache is not None:
                            fuel_mult = float(buff_data_cache.get("fuel_mult", 1.0))
                        else:
                            fuel_mult = 1.0
                    fuel_yield = int(bonuses.get("fuel_drop_yield", 1))
                    earned_fuel = int(fuel_triggers * fuel_yield * float(fuel_mult))
                    if earned_fuel > 0:
                        currencies = user.setdefault("currencies", {})
                        currencies["ref_fuel_t1"] = currencies.get("ref_fuel_t1", 0) + earned_fuel
                        currency_diff["ref_fuel_t1"] = earned_fuel

            user["last_earned_clovers"] = earned_clovers
            user["last_earned_fuel"] = earned_fuel

            await db.bulk_update_autoroll(
                [
                    {
                        "user_id": user_id,
                        "roll_count": user["roll_count"],
                        "highscore": user.get("highscore"),
                        "luck_multi": user["luck_multi"],
                        "max_luck": user.get("max_luck", 1.0),
                        "clovers_earned": user.get("clovers_earned", 0),
                        "inventory_diff": inventory_diff,
                        "currency_diff": currency_diff,
                    }
                ]
            )
        elif highscore_changed:
            await db.update_user_value("users", "highscore", user["highscore"], user_id=user_id)

        return user


# ───────────────────────────────
# INVENTORY & CURRENCY SYSTEM
# ───────────────────────────────


async def currency_add(
    user_id: str, item_key: str, amount: int = 1, user_obj: Optional[Dict[str, any]] = None
):
    """detects if item is currency or inventory based on key"""
    amt = int(amount)
    if amt == 0:
        return
    db_key, category = resolve_item_key(item_key)
    async with db.lock_user(user_id):
        ok = await db.add_item_or_currency(
            user_id, db_key, category, amt, verify_user=(user_obj is None)
        )
        if ok and user_obj is not None:
            if category == "currency":
                curr = user_obj.setdefault("currencies", {})
                curr[db_key] = curr.get(db_key, 0) + amt
            else:
                inv = user_obj.setdefault("inventory", {})
                inv[db_key] = inv.get(db_key, 0) + amt
                disc = user_obj.setdefault("discovered", {})
                disc[db_key] = True


async def currency_remove(
    user_id: str, item_key: str, amount: int = 1, user_obj: Optional[Dict[str, any]] = None
) -> bool:
    """checks correct storage location"""
    amt = int(amount)
    db_key, category = resolve_item_key(item_key)
    async with db.lock_user(user_id):
        ok = await db.remove_item_or_currency(user_id, db_key, category, amt)
        if ok and user_obj is not None:
            if category == "currency":
                currencies = user_obj.get("currencies", {})
                if db_key in currencies:
                    currencies[db_key] -= amt
                    if currencies[db_key] <= 0:
                        del currencies[db_key]
            else:
                inventory = user_obj.get("inventory", {})
                if db_key in inventory:
                    inventory[db_key] -= amt
                    if inventory[db_key] <= 0:
                        del inventory[db_key]
        return ok


async def currency_count(user_id: str, item_key: str, user_obj: Dict[str, any] = None) -> int:
    """looks in correct storage location"""
    db_key, category = resolve_item_key(item_key)
    if user_obj is not None:
        if not user_obj:
            return 0
        if category == "currency":
            return int((user_obj.get("currencies") or {}).get(db_key, 0))
        else:
            return int((user_obj.get("inventory") or {}).get(db_key, 0))

    if category == "currency":
        return await db.get_user_currency(user_id, db_key)
    else:
        return await db.get_user_inventory_item(user_id, db_key)


async def has_requirements(
    user_id: str, requirements: Dict[str, int], user_obj: Dict[str, any] = None
) -> Tuple[bool, Dict[str, int]]:
    """Checks requirements both IDs, Full Names, and Currencies"""
    user = user_obj if user_obj is not None else await ensure_user(user_id)
    missing = {}

    for item_key, need in requirements.items():
        db_key, category = resolve_item_key(item_key)

        have = 0
        if category == "currency":
            have = user.get("currencies", {}).get(db_key, 0)
        else:
            have = user.get("inventory", {}).get(db_key, 0)

        if have < need:
            missing[db_key] = need - have

    return (len(missing) == 0, missing)


async def consume_requirements(user_id: str, requirements: Dict[str, int]) -> bool:
    async with db.lock_user(user_id):
        user = await db.get_user_data(user_id)
        if not user:
            return False

        ok, missing = await has_requirements(user_id, requirements, user_obj=user)
        if not ok:
            return False

        for item_key, need in requirements.items():
            db_key, category = resolve_item_key(item_key)

            if category == "currency":
                if "currencies" not in user:
                    user["currencies"] = {}
                user["currencies"][db_key] -= need
            else:
                if "inventory" not in user:
                    user["inventory"] = {}
                user["inventory"][db_key] -= need

        await db.save_user_data(user_id, user)
        return True


async def get_item_count(user_id: str, item_key: str, user_obj: Dict[str, any] = None) -> int:
    """Wrapper for currency_count"""
    return await currency_count(user_id, item_key, user_obj=user_obj)


async def inventory_all_items_sorted(
    user_id: str, rarities_list: list, user_obj: Optional[Dict[str, any]] = None
) -> list:
    """
    Returns sorted inventory items.
    rarities_list: List of tuples (Name, Prob, ID) from RARITIES
    """
    user = user_obj if user_obj is not None else await get_user_data(user_id)
    if not user:
        return []
    inv = user.get("inventory", {})

    order = (
        RARITY_INDEX_MAP
        if rarities_list is RARITIES
        else {r[0]: idx for idx, r in enumerate(rarities_list)}
    )

    sorted_items = sorted(
        [(k, v) for k, v in inv.items() if k in order],
        key=lambda kv: order.get(kv[0], 9999),
        reverse=True,
    )
    return sorted_items


async def roll_rarities(user_id: str, count: int = 1, provided_luck: float = None) -> List[str]:
    if count <= 0:
        return []
    if provided_luck is not None:
        luck = provided_luck
    else:
        user = await ensure_user(user_id)
        if user.get("luck_override") is not None:
            luck = float(user["luck_override"])
        else:
            base_luck = float(user.get("luck_multi", 1.0))
            bonuses = await get_upgrade_effect(str(user_id), user_obj=user)
            luck = (
                (base_luck + bonuses["luck_bonus"])
                * bonuses["exp_bonus"]
                * get_event_luck_multiplier()
            )

    luck = max(1.0, float(luck or 1.0))

    if luck <= 1.0:
        weights = list(RARITY_BASE_PROBS)
    else:
        exp_range = LUCK_EXP_MAX - LUCK_EXP_MIN
        weights = [
            p * (luck ** (LUCK_EXP_MIN + (exp_range * rank)))
            for p, rank in zip(RARITY_BASE_PROBS, RARITY_RANKS)
        ]

        other_sum = sum(weights[1:])
        min_common_weight = (LUCK_COMMON_MIN_FLOOR / (1.0 - LUCK_COMMON_MIN_FLOOR)) * other_sum
        if weights[0] < min_common_weight:
            weights[0] = min_common_weight

    active_biome = None
    try:
        from systems.game.biomes import get_active_biome

        active_biome = get_active_biome()
        if active_biome:
            boosted_names = active_biome.get("rarity_names") or set()
            biome_mult = float(active_biome.get("multiplier", 1.0))
            if boosted_names and biome_mult > 1.0:
                weights = [
                    w * biome_mult if name in boosted_names else w
                    for name, w in zip(RARITY_NAMES, weights)
                ]
    except Exception as e:
        print(f"Error applying biome weight boost: {e}")

    if not is_christmas_event() and (not active_biome or active_biome.get("id") != "christmas"):
        weights = [
            0.0 if name in CHRISTMAS_RARITY_NAMES else w for name, w in zip(RARITY_NAMES, weights)
        ]

    return random.choices(RARITY_NAMES, weights=weights, k=count)


async def roll_rarity(user_id: str, provided_luck: float = None) -> str:
    res = await roll_rarities(user_id, count=1, provided_luck=provided_luck)
    return res[0] if res else RARITY_NAMES[0]


async def process_autorolls(user_ids: List[str]):
    """Process one tick of autorolls for all active users"""
    if not user_ids:
        return []

    from systems.game.buffs import evaluate_active_buffs, apply_dupe_buff
    from systems.game.industry import consume_autoroll_tick_fuel

    rare_hits = []  # List of (user_id, rarity_name, one_in, total_luck)

    for user_id in user_ids:
        async with db.lock_user(user_id):
            user = await db.get_user_data(user_id)
            if not user:
                continue

            fuel_tick = consume_autoroll_tick_fuel(user)
            if not fuel_tick["has_fuel"]:
                await db.update_autoroll_fuel(user_id, None, 0.0, 0.0, autoroll_active=False)
                await asyncio.sleep(0)
                continue

            # Luck and bonuses
            bonuses = await get_upgrade_effect(user_id, user_obj=user)
            luck_override = user.get("luck_override")
            if luck_override is not None:
                total_luck = float(luck_override)
            else:
                base_luck = float(user.get("luck_multi", 1.0))
                total_luck = (base_luck + bonuses["luck_bonus"]) * bonuses["exp_bonus"]

            buff_data = await evaluate_active_buffs(user_id, context="autoroll", user_obj=user)
            total_luck *= (
                buff_data["luck_mult"] * fuel_tick["luck_mult"] * get_event_luck_multiplier()
            )

            total_luck = max(1.0, total_luck)

            extra_rolls = bonuses.get("multi_roll", 0)
            num_rolls = max(1, 1 + int(extra_rolls / 2) + fuel_tick["extra_rolls"])

            results = await roll_rarities(user_id, count=num_rolls, provided_luck=total_luck)
            results, _ = apply_dupe_buff(results, buff_data)

            roll_count_inc = len(results)
            new_highscore = user.get("highscore")
            highscore_idx = RARITY_INDEX_MAP.get(new_highscore, -1) if new_highscore else -1

            inventory_diff = dict(Counter(results))
            rare_threshold = total_luck * 100.0

            for res in results:
                res_idx = RARITY_INDEX_MAP.get(res, -1)
                if res_idx > highscore_idx:
                    highscore_idx = res_idx
                    new_highscore = res

                # if one_in >= (total_luck * 100), it's a rare roll
                one_in = RARITY_ONE_IN_MAP.get(res)
                if one_in is not None and one_in >= rare_threshold:
                    rare_hits.append((user_id, res, one_in, total_luck))

            # Luck growth
            current_luck = user.get("luck_multi", 1.0)
            new_luck = round(current_luck + (LUCK_GROWTH_PER_ROLL * roll_count_inc), 3)
            max_luck = max(user.get("max_luck", 1.0), new_luck)

            # Autoroll intentionally grants no Clovers or T1 Fuel; only depleted fuel is emitted.
            currency_diff = dict(fuel_tick["depleted_diff"])

            update = {
                "user_id": user_id,
                "roll_count": user.get("roll_count", 0) + roll_count_inc,
                "highscore": new_highscore,
                "luck_multi": new_luck,
                "max_luck": max_luck,
                "clovers_earned": user.get("clovers_earned", 0),
                "autoroll_active": fuel_tick["still_active"],
                "autoroll_fuel_type": fuel_tick["new_fuel_type"],
                "autoroll_fuel_seconds": fuel_tick["new_fuel_seconds"],
                "autoroll_fuel_burned": fuel_tick["new_fuel_burned"],
                "inventory_diff": inventory_diff,
                "currency_diff": currency_diff,
            }
            await db.bulk_update_autoroll([update])

        # Yield between users so interactive manual rolls are not starved
        await asyncio.sleep(0)

    return rare_hits


async def _send_via_rarity_logger_webhook(channel, embed, text=None, avatar_url=None):
    channel_id = getattr(channel, "id", None)
    webhook = _WEBHOOK_CACHE.get(channel_id) if channel_id is not None else None

    if webhook is None:
        webhooks = await channel.webhooks()
        webhook = discord.utils.get(webhooks, name="Rarity Logger")
        if not webhook:
            webhook = await channel.create_webhook(name="Rarity Logger")
        if channel_id is not None:
            _WEBHOOK_CACHE[channel_id] = webhook

    try:
        if embed:
            await webhook.send(embed=embed, username="Rarity Logger", avatar_url=avatar_url)
        else:
            await webhook.send(content=text, username="Rarity Logger", avatar_url=avatar_url)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        if channel_id is not None:
            _WEBHOOK_CACHE.pop(channel_id, None)
        webhooks = await channel.webhooks()
        webhook = discord.utils.get(webhooks, name="Rarity Logger")
        if not webhook:
            webhook = await channel.create_webhook(name="Rarity Logger")
        if channel_id is not None:
            _WEBHOOK_CACHE[channel_id] = webhook

        if embed:
            await webhook.send(embed=embed, username="Rarity Logger", avatar_url=avatar_url)
        else:
            await webhook.send(content=text, username="Rarity Logger", avatar_url=avatar_url)


async def log_rare_roll(bot, user, rarity_name, one_in, total_luck):
    try:
        guild = bot.get_guild(LOG_GUILD_ID)
        if not guild:
            return
        channel = discord.utils.get(guild.text_channels, name=LOG_CHANNEL_NAME)
        if not channel:
            return

        if one_in >= (total_luck * 1000000):
            title_prefix = "♾ *OMNIVERSAL MILESTONE!!!*"
            color = discord.Color.dark_theme()
            is_embed = True
            text_size = None
        elif one_in >= (total_luck * 500000):
            title_prefix = "💠 *MULTIVERSAL MILESTONE!!*"
            color = discord.Color.purple()
            is_embed = False
            text_size = "Big"
        elif one_in >= (total_luck * 100000):
            title_prefix = "🪐 *UNIVERSAL MILESTONE!*"
            color = discord.Color.dark_purple()
            is_embed = False
            text_size = "Medium"
        elif one_in >= (total_luck * 50000):
            title_prefix = "🌌 Galactic Milestone!!!"
            color = discord.Color.dark_blue()
            is_embed = False
            text_size = "Small"
        elif one_in >= (total_luck * 10000):
            title_prefix = "🌟 Stellar Milestone!!"
            color = discord.Color.blue()
            is_embed = False
            text_size = "Small"
        elif one_in >= (total_luck * 1000):
            title_prefix = "🌍 Planetary Milestone!"
            color = discord.Color.green()
            is_embed = False
            text_size = "Tiny"
        else:
            return

        avatar_url = bot.user.display_avatar.url if getattr(bot, "user", None) else None
        if is_embed:
            embed = discord.Embed(
                title=f"{title_prefix}",
                description=f"**{user.name}** just rolled **{rarity_name}**!",
                color=color,
            )
            embed.add_field(name="Luck", value=format_number(total_luck), inline=True)
            embed.add_field(name="Rarity", value=f"1 in {one_in:,.0f}", inline=True)
            embed.set_thumbnail(url=user.display_avatar.url)
            embed.timestamp = discord.utils.utcnow()

            await _send_via_rarity_logger_webhook(channel, embed, None, avatar_url=avatar_url)
        elif text_size == "Big":
            text = f"> # {title_prefix} **{user.name}** just rolled **{rarity_name}**!"
            await _send_via_rarity_logger_webhook(channel, None, text, avatar_url=avatar_url)
        elif text_size == "Medium":
            text = f"> ## {title_prefix} **{user.name}** just rolled **{rarity_name}**!"
            await _send_via_rarity_logger_webhook(channel, None, text, avatar_url=avatar_url)
        elif text_size == "Small":
            text = f"> {title_prefix} **{user.name}** just rolled **{rarity_name}**!"
            await _send_via_rarity_logger_webhook(channel, None, text, avatar_url=avatar_url)
        elif text_size == "Tiny":
            text = f"> -# {title_prefix} **{user.name}** just rolled **{rarity_name}**!"
            await _send_via_rarity_logger_webhook(channel, None, text, avatar_url=avatar_url)

    except Exception as e:
        print(f"Failed to log rare roll: {e}")


async def log_biome_event(bot, biome_state: Dict[str, any]):
    """Announces a newly triggered server-wide Biome event in the rare-rolls channel."""
    try:
        if not bot or not biome_state:
            return
        guild = bot.get_guild(LOG_GUILD_ID)
        if not guild:
            return
        channel = discord.utils.get(guild.text_channels, name=LOG_CHANNEL_NAME)
        if not channel:
            return

        mult_val = biome_state.get("multiplier", 1.0)
        mult_str = f"x{int(mult_val)}" if float(mult_val).is_integer() else f"x{mult_val:.1f}"
        dur_mins = max(1, int(biome_state.get("duration_seconds", 900) // 60))

        embed = discord.Embed(
            title=f"{biome_state['emoji']} Server-Wide Event: {biome_state['name']}!",
            description=f"*{biome_state['description']}*\n\n"
            f"All themed rarities in this biome have a **{mult_str} chance boost** for the next **{dur_mins} minutes**!",
            color=discord.Color(biome_state.get("color", 0x5865F2)),
        )
        embed.add_field(name="Chance Boost", value=f"**{mult_str}**", inline=True)
        embed.add_field(name="Duration", value=f"**{dur_mins} minutes**", inline=True)
        embed.add_field(
            name="Affected Rarities",
            value=f"**{len(biome_state.get('rarity_names', []))}** themed rarities (use `/biome` to view)",
            inline=True,
        )
        embed.timestamp = discord.utils.utcnow()

        avatar_url = bot.user.display_avatar.url if getattr(bot, "user", None) else None
        await _send_via_rarity_logger_webhook(channel, embed, None, avatar_url=avatar_url)
    except Exception as e:
        print(f"Failed to log biome event: {e}")


# --- Upgrade Functions ---


async def get_upgrade_effect(user_id: str, user_obj: dict = None) -> Dict[str, float]:
    if user_obj is None:
        user_obj = await get_user_data(user_id)

    if not user_obj:
        return calc_upgrade_effect(user_id, {}, 1.0)

    discovered = user_obj.get("discovered", {}) or {}
    count = sum(1 for v in discovered.values() if v)
    checklist_multiplier = 1.0 + (CHECKLIST_BONUS * count)

    return calc_upgrade_effect(user_id, user_obj, checklist_multiplier)


async def get_checklist_bonus(user_id: str) -> Dict[str, float]:
    user = await ensure_user(user_id)
    discovered = user.get("discovered", {}) or {}
    count = sum(1 for v in discovered.values() if v)
    multiplier = 1.0 + (CHECKLIST_BONUS * count)
    return {"exp_bonus": multiplier, "discovered_count": count}


# --- Urch Parameters Functions ---


async def get_user_ai_params(user_id: str) -> Dict[str, any]:
    await db.ensure_user_params(user_id)
    params = await db.get_user_params(user_id)

    for k, v in DEFAULT_AI_PARAMS.items():
        if k not in params or params[k] is None:
            params[k] = v

    return params


async def set_user_ai_param(user_id: str, param_name: str, value: any):
    await db.ensure_user_params(user_id)
    await db.set_user_param(user_id, param_name, value)


# --- Summary Functions ---


async def get_last_summary_time(user_id: str) -> Optional[str]:
    params = await db.get_user_params(user_id)
    return params.get("last_summary_time")


async def update_last_summary_time(user_id: str):
    import datetime

    await set_user_ai_param(user_id, "last_summary_time", datetime.datetime.now().isoformat())


async def get_unsummarized_messages(user_id: str) -> List[Dict[str, str]]:
    last_time = await get_last_summary_time(user_id)
    return await db.get_unsummarized_messages(user_id, last_time)


# --- Persona Functions ---


async def get_user_personas(user_id: str) -> Tuple[Dict[str, Dict[str, str]], str]:
    return await db.get_user_personas(user_id)


async def add_new_persona(user_id: str, name: str, user_p: str, ai_p: str) -> Tuple[bool, str]:
    personas, _ = await db.get_user_personas(user_id)
    if len(personas) >= 10:
        return False, "Max 10 personas allowed."
    if name in personas:
        return False, "Persona name already exists."

    success = await db.add_persona(user_id, name, user_p, ai_p)
    return success, "Success" if success else "Failed to add persona"


async def delete_user_persona(user_id: str, name: str) -> bool:
    return await db.delete_persona(user_id, name)


async def equip_user_persona(user_id: str, name: str) -> bool:
    return await db.equip_persona(user_id, name)


async def edit_existing_persona(user_id: str, name: str, user_p: str, ai_p: str) -> bool:
    return await db.edit_persona(user_id, name, user_p, ai_p)


async def get_messages_for_context(
    user_id, is_dm, guild_id=None, include_internal=False, read_only=True, channel_id=None
):
    return await db.get_messages_for_context(
        user_id if is_dm else None,
        guild_id if not is_dm else None,
        DM_HISTORY_LIMIT if is_dm else SERVER_HISTORY_LIMIT,
        include_internal,
        read_only,
        channel_id=channel_id if not is_dm else None,
    )


async def append_message_for_context(
    user_id, is_dm, role, content, guild_id=None, message_ids=None, author_id=None, channel_id=None
):
    db_user_id = str(user_id) if is_dm else None
    db_guild_id = str(guild_id) if not is_dm and guild_id else None
    final_author_id = str(author_id) if author_id else None
    final_channel_id = str(channel_id) if not is_dm and channel_id else None
    max_history = DM_HISTORY_LIMIT if is_dm else SERVER_HISTORY_LIMIT

    await db.add_conversation_message(
        user_id=db_user_id,
        guild_id=db_guild_id,
        role=role,
        content=content,
        message_ids=message_ids,
        author_id=final_author_id,
        max_history=max_history,
        channel_id=final_channel_id,
    )


async def update_message_in_history(
    user_id, is_dm, guild_id, message_id, new_content, new_message_ids=None, channel_id=None
):
    return await db.update_message_in_history(
        user_id,
        is_dm,
        guild_id,
        message_id,
        new_content,
        new_message_ids,
        channel_id=channel_id if not is_dm else None,
    )


async def delete_message_from_history(user_id, is_dm, guild_id, message_id, channel_id=None):
    return await db.delete_message_from_history(
        user_id, is_dm, guild_id, message_id, channel_id=channel_id if not is_dm else None
    )


async def check_reaction_permission(
    user_id, is_dm, guild_id, bot_msg_id, reactor_id, channel_id=None
):
    return await db.check_reaction_permission(
        user_id,
        is_dm,
        guild_id,
        bot_msg_id,
        reactor_id,
        channel_id=channel_id if not is_dm else None,
    )


async def get_context_for_message(user_id, is_dm, guild_id, message_id, channel_id=None):
    return await db.get_context_for_message(
        user_id, is_dm, guild_id, message_id, channel_id=channel_id if not is_dm else None
    )


async def get_original_author_for_message(user_id, is_dm, guild_id, message_id, channel_id=None):
    return await db.get_original_author_for_message(
        user_id, is_dm, guild_id, message_id, channel_id=channel_id if not is_dm else None
    )


async def get_message_ids_for_reply(user_id, is_dm, guild_id, message_id, channel_id=None):
    return await db.get_message_ids_for_reply(
        user_id, is_dm, guild_id, message_id, channel_id=channel_id if not is_dm else None
    )


def format_number(num: float) -> str:
    if num < 1000:
        return f"{num:.2f}"

    suffixes = ["", "k", "M", "B", "T", "Qa", "Qn", "Sx", "Sp", "Oc", "No", "Dc", "Ud", "Dd"]
    magnitude = 0
    while round(abs(num), 2) >= 1000 and magnitude < len(suffixes) - 1:
        magnitude += 1
        num /= 1000.0

    if abs(num) >= 10000:
        return f"{num:.2e}"
    return f"{num:.2f}{suffixes[magnitude]}"


__all__ = [
    "db",
    "MODEL_LIST",
    "DEFAULT_AI_PARAMS",
    "LUCK_GROWTH_PER_ROLL",
    "CHECKLIST_BONUS",
    "RARITY_ID_TO_NAME",
    "RARITY_INDEX_MAP",
    "RARITY_WEIGHT_MAP",
    "RARITY_ONE_IN_MAP",
    "ensure_user",
    "get_user_data",
    "save_user_data",
    "currency_add",
    "currency_remove",
    "currency_count",
    "has_requirements",
    "consume_requirements",
    "inventory_all_items_sorted",
    "get_upgrade_effect",
    "get_checklist_bonus",
    "get_user_ai_params",
    "set_user_ai_param",
    "get_last_summary_time",
    "update_last_summary_time",
    "get_unsummarized_messages",
    "get_user_personas",
    "add_new_persona",
    "delete_user_persona",
    "equip_user_persona",
    "edit_existing_persona",
    "get_messages_for_context",
    "append_message_for_context",
    "update_message_in_history",
    "delete_message_from_history",
    "check_reaction_permission",
    "get_context_for_message",
    "get_original_author_for_message",
    "get_message_ids_for_reply",
    "format_number",
    "process_autorolls",
    "log_rare_roll",
    "log_biome_event",
    "roll_rarity",
    "roll_rarities",
    "update_user_data",
]
