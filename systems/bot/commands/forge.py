# systems/bot/commands/forge.py
from __future__ import annotations

import time

import discord
from discord import app_commands
from discord.ext import commands

from systems.core.database import db
from systems.game.industry import (
    calc_forge_batch,
    calc_job_progress,
    calc_max_forge_qty,
    cancel_industrial_job,
    claim_all_ready_jobs,
    format_duration,
    get_forge_slots,
    start_forge_job,
)
from systems.game.refineryrecipes import (
    FORGE_RECIPES,
    REFINERY_FUEL_TIERS,
    get_item_display_name,
)
from systems.game.utils import ensure_user, get_item_count, get_upgrade_effect


class ForgeQtyModal(discord.ui.Modal, title="Start Forging Fuel"):
    amount = discord.ui.TextInput(
        label="Batch quantity",
        placeholder="e.g. 1, 5, max",
        default="1",
        required=True,
        max_length=8,
    )

    def __init__(self, view: ForgeView):
        super().__init__()
        self.forge_view = view

    async def on_submit(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.forge_view.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)

        raw = str(self.amount.value).replace(",", "").strip()
        if raw.lower() in {"max", "all"}:
            user = await ensure_user(self.forge_view.user_id)
            qty = calc_max_forge_qty(self.forge_view.selected_recipe, user)
            if qty <= 0:
                return await interaction.response.send_message(
                    "Not enough materials.", ephemeral=True
                )
        else:
            try:
                qty = int(raw)
            except ValueError:
                qty = 0

            if qty <= 0:
                return await interaction.response.send_message(
                    "Enter a whole number greater than 0, or `max`.", ephemeral=True
                )

        ok, msg = await start_forge_job(
            self.forge_view.user_id,
            self.forge_view.selected_recipe,
            qty,
        )
        await self.forge_view.refresh_state()
        self.forge_view.status_banner = ("✅ " if ok else "❌ ") + msg
        self.forge_view.rebuild_components()
        await interaction.response.edit_message(
            embed=await self.forge_view.format_embed(), view=self.forge_view
        )


class ForgeRecipeSelect(discord.ui.Select):
    def __init__(self, view: ForgeView):
        self.forge_view = view
        options = []
        for rid, r in FORGE_RECIPES.items():
            min_f = int(r["min_forge_tier"])
            locked = view.forge_tier < min_f
            if locked:
                desc = f"Requires Forge T{min_f}"
            else:
                bonus_pct = 50 * (view.forge_tier - min_f)
                desc = f"Base {format_duration(r['base_time'])} • +{bonus_pct}% speed"
            options.append(
                discord.SelectOption(
                    label=r["name"][:100],
                    value=rid,
                    description=desc[:100],
                    default=(rid == view.selected_recipe),
                )
            )
        super().__init__(
            placeholder="Select fuel recipe...",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.forge_view.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        self.forge_view.selected_recipe = self.values[0]
        self.forge_view.status_banner = None
        await self.forge_view.refresh_state()
        self.forge_view.rebuild_components()
        await interaction.response.edit_message(
            embed=await self.forge_view.format_embed(), view=self.forge_view
        )


class ForgeView(discord.ui.View):
    def __init__(self, user_id: str, user_data: dict, jobs: list[dict], forge_tier: int):
        super().__init__(timeout=240)
        self.user_id = str(user_id)
        self.user_data = user_data
        self.jobs = jobs
        self.forge_tier = int(forge_tier)
        self.selected_recipe = next(iter(FORGE_RECIPES.keys()))
        self.status_banner: str | None = None
        self.rebuild_components()

    async def refresh_state(self):
        self.user_data = await ensure_user(self.user_id)
        bonuses = await get_upgrade_effect(self.user_id, user_obj=self.user_data)
        self.forge_tier = int(bonuses.get("forge_tier", 0))
        self.jobs = await db.get_industrial_jobs(self.user_id, machine="forge")

    def rebuild_components(self):
        self.clear_items()
        now = time.time()

        self.add_item(ForgeRecipeSelect(self))

        max_slots = get_forge_slots(self.forge_tier)
        has_free_slot = len(self.jobs) < max_slots
        has_ready = any(calc_job_progress(j, now=now)["is_done"] for j in self.jobs)
        has_running = any(not calc_job_progress(j, now=now)["is_done"] for j in self.jobs)
        recipe = FORGE_RECIPES[self.selected_recipe]
        locked = self.forge_tier < int(recipe["min_forge_tier"])
        max_qty = calc_max_forge_qty(self.selected_recipe, self.user_data)

        forge_btn = discord.ui.Button(
            label="🔥 Forge",
            style=discord.ButtonStyle.success,
            disabled=(locked or not has_free_slot),
            row=1,
        )
        forge_btn.callback = self.on_start
        self.add_item(forge_btn)

        max_btn = discord.ui.Button(
            label="⚡ Max",
            style=discord.ButtonStyle.primary,
            disabled=(locked or not has_free_slot or max_qty < 1),
            row=1,
        )
        max_btn.callback = self.on_start_max
        self.add_item(max_btn)

        claim_btn = discord.ui.Button(
            label="✅ Claim",
            style=discord.ButtonStyle.success if has_ready else discord.ButtonStyle.secondary,
            disabled=not has_ready,
            row=1,
        )
        claim_btn.callback = self.on_claim
        self.add_item(claim_btn)

        cancel_btn = discord.ui.Button(
            label="🛑 Cancel",
            style=discord.ButtonStyle.danger,
            disabled=not has_running,
            row=1,
        )
        cancel_btn.callback = self.on_cancel
        self.add_item(cancel_btn)

        refresh_btn = discord.ui.Button(label="🔄", style=discord.ButtonStyle.secondary, row=1)
        refresh_btn.callback = self.on_refresh
        self.add_item(refresh_btn)

    async def on_start(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        await interaction.response.send_modal(ForgeQtyModal(self))

    async def on_start_max(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        await self.refresh_state()
        qty = calc_max_forge_qty(self.selected_recipe, self.user_data)
        if qty < 1:
            self.status_banner = "❌ Not enough materials."
        else:
            ok, msg = await start_forge_job(self.user_id, self.selected_recipe, qty)
            await self.refresh_state()
            self.status_banner = ("✅ " if ok else "❌ ") + msg
        self.rebuild_components()
        await interaction.response.edit_message(embed=await self.format_embed(), view=self)

    async def on_claim(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        count, outputs = await claim_all_ready_jobs(self.user_id, machine="forge")
        await self.refresh_state()
        if count > 0:
            summary = ", ".join(
                f"{amt:,}x {get_item_display_name(k)}" for k, amt in outputs.items()
            )
            self.status_banner = f"✅ Claimed {summary}."
        else:
            self.status_banner = "No completed fuel to claim."
        self.rebuild_components()
        await interaction.response.edit_message(embed=await self.format_embed(), view=self)

    async def on_cancel(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        await self.refresh_state()
        now = time.time()
        running = [j for j in self.jobs if not calc_job_progress(j, now=now)["is_done"]]
        if not running:
            return await interaction.response.send_message(
                "No running job to cancel.", ephemeral=True
            )
        ok, msg, _, _ = await cancel_industrial_job(self.user_id, running[0]["id"])
        await self.refresh_state()
        self.status_banner = ("🛑 " if ok else "❌ ") + msg
        self.rebuild_components()
        await interaction.response.edit_message(embed=await self.format_embed(), view=self)

    async def on_refresh(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        await self.refresh_state()
        self.rebuild_components()
        await interaction.response.edit_message(embed=await self.format_embed(), view=self)

    async def format_embed(self) -> discord.Embed:
        now = time.time()
        embed = discord.Embed(title="🔥 Thermal Forge", color=discord.Color.red())
        if self.status_banner:
            embed.description = self.status_banner

        if self.jobs:
            job = self.jobs[0]
            r = FORGE_RECIPES.get(job["recipe_id"])
            r_name = r["name"] if r else job["recipe_id"]
            prog = calc_job_progress(job, now=now)
            if prog["is_done"]:
                status = f"{job['qty']:,}x {r_name} — ✅ **Ready**"
            else:
                status = (
                    f"{job['qty']:,}x {r_name} — <t:{int(job['ends_at'])}:R> "
                    f"({prog['completed_units']}/{job['qty']})"
                )
        else:
            status = "Idle"
        embed.add_field(name="Status", value=status, inline=False)

        recipe = FORGE_RECIPES[self.selected_recipe]
        min_f = int(recipe["min_forge_tier"])
        locked = self.forge_tier < min_f
        in_lines = []
        for item_key, need in recipe["input"].items():
            have = await get_item_count(self.user_id, item_key, user_obj=self.user_data)
            mark = "✅" if have >= need else "❌"
            in_lines.append(f"{mark} {get_item_display_name(item_key)}: {have:,}/{need:,}")

        out_lines = [f"{amt:,}x {get_item_display_name(k)}" for k, amt in recipe["output"].items()]
        if locked:
            time_line = (
                f"Base `{format_duration(recipe['base_time'])}` • 🔒 Requires Forge T{min_f}"
            )
        else:
            batch = calc_forge_batch(self.selected_recipe, 1, self.forge_tier)
            bonus_pct = int(round((batch["speed_mult"] - 1.0) * 100))
            time_line = (
                f"`{format_duration(batch['unit_seconds'])}` per batch (+{bonus_pct}% speed)"
            )

        max_qty = calc_max_forge_qty(self.selected_recipe, self.user_data)
        max_note = f"\n**Max:** {max_qty:,}" if not locked else ""
        embed.add_field(
            name=recipe["name"],
            value=f"**Output:** {', '.join(out_lines)}\n**Time:** {time_line}{max_note}",
            inline=False,
        )
        embed.add_field(name="Cost", value="\n".join(in_lines), inline=False)

        currencies = self.user_data.get("currencies") or {}
        fuel_lines = [
            f"T{t} {info['short']}: **{int(currencies.get(info['id'], 0)):,}**"
            for t, info in REFINERY_FUEL_TIERS.items()
            if int(currencies.get(info["id"], 0)) > 0
        ]
        embed.add_field(
            name="Fuel Stockpile",
            value=" • ".join(fuel_lines) if fuel_lines else "None",
            inline=False,
        )

        embed.set_footer(text=f"Thermal Forge T{self.forge_tier} • Max Fuel T{self.forge_tier + 1}")
        return embed


class ForgeCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="forge", description="Upgrade Refinery Fuel in the Thermal Forge")
    async def forge(self, interaction: discord.Interaction):
        user_id = str(interaction.user.id)
        user = await ensure_user(user_id)
        bonuses = await get_upgrade_effect(user_id, user_obj=user)
        forge_tier = int(bonuses.get("forge_tier", 0))
        if forge_tier < 1:
            return await interaction.response.send_message(
                "Unlock **Thermal Forge** in `/upgrades` first.", ephemeral=True
            )

        jobs = await db.get_industrial_jobs(user_id, machine="forge")
        view = ForgeView(user_id, user, jobs, forge_tier)
        embed = await view.format_embed()
        await interaction.response.send_message(embed=embed, view=view)


async def setup(bot):
    await bot.add_cog(ForgeCommand(bot))
