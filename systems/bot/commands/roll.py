import asyncio
from collections import Counter

import discord
from discord import app_commands
from discord.ext import commands

from systems.core.database import db
from systems.game.biomes import format_active_biome_banner
from systems.game.buffs import apply_dupe_buff, evaluate_active_buffs
from systems.game.events import get_active_event_banner, get_event_luck_multiplier
from systems.game.raritylist import RARITIES
from systems.game.utils import (
    RARITY_INDEX_MAP,
    ensure_user,
    format_number,
    get_upgrade_effect,
    log_rare_roll,
    roll_rarities,
    update_user_data,
)

RARITY_ORDER = [r[0] for r in RARITIES]
RARITY_WEIGHT_MAP = {r[0]: r[1] for r in RARITIES}
TOTAL_RARITY_WEIGHT = sum(r[1] for r in RARITIES)


def _build_roll_footer(buff_data: dict) -> str:
    parts = []
    event_banner = get_active_event_banner()
    if event_banner:
        parts.append(event_banner)
    if buff_data.get("active_names"):
        parts.append(f"Active Potions: {', '.join(buff_data['active_names'])}")
    biome_banner = format_active_biome_banner()
    if biome_banner:
        parts.append(f"Biome: {biome_banner}")
    return " • ".join(parts)


async def _dispatch_rare_roll_logs(bot, user, all_rolls: list[str], total_luck: float):
    threshold = max(1.0, float(total_luck or 0.0)) * 100.0
    for r in all_rolls:
        weight = RARITY_WEIGHT_MAP.get(r)
        if weight and (TOTAL_RARITY_WEIGHT / weight) >= threshold:
            await check_and_log_rarity(bot, user, r, total_luck=total_luck)


class ButtonView(discord.ui.View):
    def __init__(self, user_id, rarity, bot):
        super().__init__()
        self.user_id = str(user_id)
        self.rarity = rarity
        self.bot = bot

    @discord.ui.button(label="Reroll", style=discord.ButtonStyle.primary)
    async def reroll(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        if str(interaction.user.id) != self.user_id:
            await interaction.followup.send("This isn't your menu.", ephemeral=True)
            return

        async with db.lock_user(self.user_id):
            user = await ensure_user(self.user_id)
            bonuses = await get_upgrade_effect(self.user_id, user_obj=user)

            luck_override = user.get("luck_override")
            if luck_override is not None:
                luck = float(luck_override)
            else:
                base_luck = user.get("luck_multi", 1.0)
                luck = (base_luck + bonuses.get("luck_bonus", 0.0)) * bonuses.get("exp_bonus", 1.0)

            buff_data = await evaluate_active_buffs(self.user_id, context="manual", user_obj=user)
            luck *= buff_data["luck_mult"] * get_event_luck_multiplier()
            luck = max(1.0, float(luck or 0.0))

            extra_rolls = bonuses.get("multi_roll", 0) + buff_data["extra_rolls"]
            total_rolls = 1 + extra_rolls

            all_rolls = await roll_rarities(self.user_id, count=total_rolls, provided_luck=luck)
            all_rolls, duped_rolls = apply_dupe_buff(all_rolls, buff_data)
            updated_user = await update_user_data(
                self.user_id,
                all_rolls,
                action="keep",
                clover_mult=buff_data.get("clover_mult", 1.0),
                fuel_mult=buff_data.get("fuel_mult", 1.0),
                user_obj=user,
            )
            if not updated_user:
                updated_user = user

        counts = Counter(all_rolls)
        sorted_results = sorted(
            counts.items(),
            key=lambda x: RARITY_INDEX_MAP.get(x[0], -1),
            reverse=True,
        )

        summary = "\n".join(
            f"x{count} {rarity}" if count > 1 else rarity for rarity, count in sorted_results
        )
        if duped_rolls:
            dupe_counts = Counter(duped_rolls)
            dupe_str = ", ".join(f"x{c} {r}" if c > 1 else r for r, c in dupe_counts.items())
            summary += f"\n\n🧬 **Duped!** (+{dupe_str})"

        drops = []
        earned_clovers = updated_user.get("last_earned_clovers", 0)
        if earned_clovers > 0:
            drops.append(f"☘ +{earned_clovers} Clover{'s' if earned_clovers > 1 else ''}")
        earned_fuel = updated_user.get("last_earned_fuel", 0)
        if earned_fuel > 0:
            drops.append(f"🛢️ +{earned_fuel} Crude Oil")
        if drops:
            summary += "\n\n" + " • ".join(drops) + "!"

        new_roll_count = updated_user.get("roll_count", user.get("roll_count", 0))
        new_highscore = updated_user.get(
            "highscore", user.get("highscore", all_rolls[0] if all_rolls else "")
        )

        new_embed = discord.Embed(title="🎲 Roll Result 🎲", color=discord.Color.blurple())
        new_embed.description = f"**{summary}**"
        new_embed.add_field(name="Rolls", value=f"{int(new_roll_count):,}", inline=True)
        new_embed.add_field(name="Best Roll", value=new_highscore, inline=True)
        new_embed.add_field(name="Luck", value=format_number(luck), inline=True)

        footer_text = _build_roll_footer(buff_data)
        if footer_text:
            new_embed.set_footer(text=footer_text)

        self.rarity = all_rolls[0] if all_rolls else self.rarity

        await interaction.edit_original_response(embed=new_embed, view=self)
        asyncio.create_task(_dispatch_rare_roll_logs(self.bot, interaction.user, all_rolls, luck))


async def check_and_log_rarity(bot, user, rarity_name, total_luck=None):
    try:
        if total_luck is None:
            user_id = str(user.id)
            user_data = await ensure_user(user_id)

            if user_data.get("luck_override") is not None:
                total_luck = float(user_data["luck_override"])
            else:
                base = user_data.get("luck_multi", 1.0)
                bonuses = await get_upgrade_effect(user_id, user_obj=user_data)
                total_luck = (base + bonuses.get("luck_bonus", 0.0)) * bonuses.get("exp_bonus", 1.0)

        total_luck = max(1.0, float(total_luck or 0.0))

        weight = RARITY_WEIGHT_MAP.get(rarity_name)
        if weight is None:
            return

        one_in = TOTAL_RARITY_WEIGHT / weight

        if one_in >= (total_luck * 100):
            await log_rare_roll(bot, user, rarity_name, one_in, total_luck)

    except Exception as e:
        print(f"Error checking rarity log: {e}")


class RollCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="roll", description="Roll for a rarity")
    async def roll(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        user_id = str(interaction.user.id)
        async with db.lock_user(user_id):
            user = await ensure_user(user_id)
            bonuses = await get_upgrade_effect(user_id, user_obj=user)

            luck_override = user.get("luck_override")
            if luck_override is not None:
                luck = float(luck_override)
            else:
                base_luck = user.get("luck_multi", 1.0)
                luck = (base_luck + bonuses.get("luck_bonus", 0.0)) * bonuses.get("exp_bonus", 1.0)

            buff_data = await evaluate_active_buffs(user_id, context="manual", user_obj=user)
            luck *= buff_data["luck_mult"] * get_event_luck_multiplier()
            luck = max(1.0, float(luck or 0.0))

            extra_rolls = bonuses.get("multi_roll", 0) + buff_data["extra_rolls"]
            total_rolls = 1 + extra_rolls

            all_rolls = await roll_rarities(user_id, count=total_rolls, provided_luck=luck)
            all_rolls, duped_rolls = apply_dupe_buff(all_rolls, buff_data)
            updated_user = await update_user_data(
                user_id,
                all_rolls,
                action="keep",
                clover_mult=buff_data.get("clover_mult", 1.0),
                fuel_mult=buff_data.get("fuel_mult", 1.0),
                user_obj=user,
            )
            if not updated_user:
                updated_user = user

        counts = Counter(all_rolls)
        sorted_results = sorted(
            counts.items(),
            key=lambda x: RARITY_INDEX_MAP.get(x[0], -1),
            reverse=True,
        )

        summary = "\n".join(
            f"x{count} {rarity}" if count > 1 else rarity for rarity, count in sorted_results
        )
        if duped_rolls:
            dupe_counts = Counter(duped_rolls)
            dupe_str = ", ".join(f"x{c} {r}" if c > 1 else r for r, c in dupe_counts.items())
            summary += f"\n\n🧬 **Duped!** (+{dupe_str})"

        drops = []
        earned_clovers = updated_user.get("last_earned_clovers", 0)
        if earned_clovers > 0:
            drops.append(f"☘ +{earned_clovers} Clover{'s' if earned_clovers > 1 else ''}")
        earned_fuel = updated_user.get("last_earned_fuel", 0)
        if earned_fuel > 0:
            drops.append(f"🛢️ +{earned_fuel} Crude Oil")
        if drops:
            summary += "\n\n" + " • ".join(drops) + "!"

        roll_count = updated_user.get("roll_count", user.get("roll_count", 0))
        highscore = updated_user.get("highscore", all_rolls[0] if all_rolls else "")

        embed = discord.Embed(title="🎲 Roll Result 🎲", color=discord.Color.blurple())
        embed.description = f"**{summary}**"
        embed.add_field(name="Rolls", value=f"{int(roll_count):,}", inline=True)
        embed.add_field(name="Best Roll", value=highscore, inline=True)
        embed.add_field(name="Luck", value=format_number(luck), inline=True)

        footer_text = _build_roll_footer(buff_data)
        if footer_text:
            embed.set_footer(text=footer_text)

        first_rarity = all_rolls[0] if all_rolls else ""
        view = ButtonView(user_id, first_rarity, self.bot)
        await interaction.followup.send(embed=embed, view=view)
        asyncio.create_task(_dispatch_rare_roll_logs(self.bot, interaction.user, all_rolls, luck))


async def setup(bot):
    await bot.add_cog(RollCommand(bot))
