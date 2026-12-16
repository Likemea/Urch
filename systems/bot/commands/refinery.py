# systems/bot/commands/refinery.py
from __future__ import annotations

import time

import discord
from discord import app_commands
from discord.ext import commands

from systems.core.database import db
from systems.game.industry import (
    calc_job_progress,
    calc_max_refinery_qty,
    calc_refinery_batch,
    cancel_industrial_job,
    claim_all_ready_jobs,
    format_duration,
    start_refinery_job,
)
from systems.game.refineryrecipes import (
    ITEM_DATA,
    REFINERY_FUEL_TIERS,
    REFINERY_RECIPES,
    get_item_display_name,
)
from systems.game.upgrades import get_refinery_slots
from systems.game.utils import ensure_user, get_item_count, get_upgrade_effect

TABS = ("compounds", "autoroll_fuel", "stash")


def _recipes_for_tab(tab: str) -> list[str]:
    return [rid for rid, r in REFINERY_RECIPES.items() if r["tab"] == tab]


class RefineQtyModal(discord.ui.Modal, title="Start Refining"):
    amount = discord.ui.TextInput(
        label="Batch quantity",
        placeholder="e.g. 1, 5, max",
        default="1",
        required=True,
        max_length=8,
    )

    def __init__(self, view: RefineryView):
        super().__init__()
        self.ref_view = view

    async def on_submit(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.ref_view.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)

        raw = str(self.amount.value).replace(",", "").strip()
        if raw.lower() in {"max", "all"}:
            user = await ensure_user(self.ref_view.user_id)
            qty = calc_max_refinery_qty(
                self.ref_view.selected_recipe,
                self.ref_view.selected_fuel_tier,
                user,
            )
            if qty <= 0:
                return await interaction.response.send_message(
                    "Not enough materials or fuel.", ephemeral=True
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

        ok, msg = await start_refinery_job(
            self.ref_view.user_id,
            self.ref_view.selected_recipe,
            qty,
            self.ref_view.selected_fuel_tier,
        )
        await self.ref_view.refresh_state()
        self.ref_view.status_banner = ("✅ " if ok else "❌ ") + msg
        self.ref_view.rebuild_components()
        await interaction.response.edit_message(
            embed=await self.ref_view.format_embed(), view=self.ref_view
        )


class CancelSlotModal(discord.ui.Modal, title="Cancel Refinery Job"):
    slot_num = discord.ui.TextInput(
        label="Slot number to cancel",
        placeholder="e.g. 1",
        required=True,
        max_length=4,
    )

    def __init__(self, view: RefineryView, default_slot: int):
        super().__init__()
        self.ref_view = view
        self.slot_num.default = str(default_slot)

    async def on_submit(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.ref_view.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)

        try:
            target_slot = int(str(self.slot_num.value).strip()) - 1
        except ValueError:
            return await interaction.response.send_message(
                "Enter a valid slot number.", ephemeral=True
            )

        await self.ref_view.refresh_state()
        job = next((j for j in self.ref_view.jobs if int(j["slot_idx"]) == target_slot), None)
        if not job:
            return await interaction.response.send_message(
                f"No active job in Slot {target_slot + 1}.", ephemeral=True
            )
        if calc_job_progress(job)["is_done"]:
            return await interaction.response.send_message(
                f"Slot {target_slot + 1} is already ready to claim.", ephemeral=True
            )

        ok, msg, _, _ = await cancel_industrial_job(self.ref_view.user_id, job["id"])
        await self.ref_view.refresh_state()
        self.ref_view.status_banner = ("🛑 " if ok else "❌ ") + msg
        self.ref_view.rebuild_components()
        await interaction.response.edit_message(
            embed=await self.ref_view.format_embed(), view=self.ref_view
        )


class RefineryRecipeSelect(discord.ui.Select):
    def __init__(self, view: RefineryView):
        self.ref_view = view
        recipe_ids = _recipes_for_tab(view.tab)
        options = []
        for rid in recipe_ids[:25]:
            r = REFINERY_RECIPES[rid]
            locked = view.refinery_tier < int(r["refinery_tier"])
            prefix = f"[T{r['refinery_tier']} Locked] " if locked else f"[T{r['refinery_tier']}] "
            options.append(
                discord.SelectOption(
                    label=f"{prefix}{r['name']}"[:100],
                    value=rid,
                    description=f"Base {format_duration(r['base_time'])} • Min T{r['min_fuel_tier']} Fuel"[
                        :100
                    ],
                    default=(rid == view.selected_recipe),
                )
            )
        super().__init__(
            placeholder="Select recipe...",
            min_values=1,
            max_values=1,
            options=options,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.ref_view.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)

        self.ref_view.selected_recipe = self.values[0]
        min_fuel = int(REFINERY_RECIPES[self.ref_view.selected_recipe]["min_fuel_tier"])
        if self.ref_view.selected_fuel_tier < min_fuel:
            self.ref_view.selected_fuel_tier = min_fuel
        self.ref_view.status_banner = None
        await self.ref_view.refresh_state()
        self.ref_view.rebuild_components()
        await interaction.response.edit_message(
            embed=await self.ref_view.format_embed(), view=self.ref_view
        )


class RefineryFuelSelect(discord.ui.Select):
    def __init__(self, view: RefineryView):
        self.ref_view = view
        recipe = REFINERY_RECIPES[view.selected_recipe]
        min_fuel = int(recipe["min_fuel_tier"])
        currencies = view.user_data.get("currencies") or {}

        options = []
        for tier, info in REFINERY_FUEL_TIERS.items():
            if tier < min_fuel:
                continue
            owned = int(currencies.get(info["id"], 0))
            speed = 2 ** (tier - min_fuel)
            options.append(
                discord.SelectOption(
                    label=f"T{tier} {info['short']} ({owned:,})"[:100],
                    value=str(tier),
                    description=f"{speed}x speed",
                    default=(tier == view.selected_fuel_tier),
                )
            )
        super().__init__(
            placeholder="Select fuel...",
            min_values=1,
            max_values=1,
            options=options,
            row=2,
        )

    async def callback(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.ref_view.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)

        self.ref_view.selected_fuel_tier = int(self.values[0])
        self.ref_view.status_banner = None
        await self.ref_view.refresh_state()
        self.ref_view.rebuild_components()
        await interaction.response.edit_message(
            embed=await self.ref_view.format_embed(), view=self.ref_view
        )


class RefineryView(discord.ui.View):
    def __init__(self, user_id: str, user_data: dict, jobs: list[dict], refinery_tier: int):
        super().__init__(timeout=240)
        self.user_id = str(user_id)
        self.user_data = user_data
        self.jobs = jobs
        self.refinery_tier = int(refinery_tier)
        self.tab = "compounds"
        self.selected_recipe = _recipes_for_tab("compounds")[0]
        self.selected_fuel_tier = int(REFINERY_RECIPES[self.selected_recipe]["min_fuel_tier"])
        self.status_banner: str | None = None
        self.rebuild_components()

    async def refresh_state(self):
        self.user_data = await ensure_user(self.user_id)
        bonuses = await get_upgrade_effect(self.user_id, user_obj=self.user_data)
        self.refinery_tier = int(bonuses.get("refinery_tier", 0))
        self.jobs = await db.get_industrial_jobs(self.user_id, machine="refinery")

    def rebuild_components(self):
        self.clear_items()
        now = time.time()

        for tab_id, label in (
            ("compounds", "⚙️ Compounds"),
            ("autoroll_fuel", "🍀 Clover Fuel"),
            ("stash", "📦 Stash"),
        ):
            btn = discord.ui.Button(
                label=label,
                style=(
                    discord.ButtonStyle.primary
                    if self.tab == tab_id
                    else discord.ButtonStyle.secondary
                ),
                row=0,
            )
            btn.callback = self._make_tab_callback(tab_id)
            self.add_item(btn)

        refresh_btn = discord.ui.Button(label="🔄", style=discord.ButtonStyle.secondary, row=0)
        refresh_btn.callback = self.on_refresh
        self.add_item(refresh_btn)

        if self.tab != "stash":
            valid_ids = _recipes_for_tab(self.tab)
            if self.selected_recipe not in valid_ids:
                self.selected_recipe = valid_ids[0]
            min_fuel = int(REFINERY_RECIPES[self.selected_recipe]["min_fuel_tier"])
            if self.selected_fuel_tier < min_fuel:
                self.selected_fuel_tier = min_fuel

            self.add_item(RefineryRecipeSelect(self))
            self.add_item(RefineryFuelSelect(self))

        has_ready = any(calc_job_progress(j, now=now)["is_done"] for j in self.jobs)
        has_running = any(not calc_job_progress(j, now=now)["is_done"] for j in self.jobs)
        max_slots = get_refinery_slots(self.refinery_tier)
        has_free_slot = len(self.jobs) < max_slots

        if self.tab != "stash":
            recipe = REFINERY_RECIPES[self.selected_recipe]
            locked = self.refinery_tier < int(recipe["refinery_tier"])
            max_qty = calc_max_refinery_qty(
                self.selected_recipe, self.selected_fuel_tier, self.user_data
            )
            start_btn = discord.ui.Button(
                label="▶️ Refine",
                style=discord.ButtonStyle.success,
                disabled=(locked or not has_free_slot),
                row=3,
            )
            start_btn.callback = self.on_start
            self.add_item(start_btn)

            max_btn = discord.ui.Button(
                label="⚡ Max",
                style=discord.ButtonStyle.primary,
                disabled=(locked or not has_free_slot or max_qty < 1),
                row=3,
            )
            max_btn.callback = self.on_start_max
            self.add_item(max_btn)

        claim_btn = discord.ui.Button(
            label="✅ Claim",
            style=discord.ButtonStyle.success if has_ready else discord.ButtonStyle.secondary,
            disabled=not has_ready,
            row=3,
        )
        claim_btn.callback = self.on_claim_ready
        self.add_item(claim_btn)

        cancel_btn = discord.ui.Button(
            label="🛑 Cancel",
            style=discord.ButtonStyle.danger,
            disabled=not has_running,
            row=3,
        )
        cancel_btn.callback = self.on_cancel
        self.add_item(cancel_btn)

    def _make_tab_callback(self, tab_id: str):
        async def _cb(interaction: discord.Interaction):
            if str(interaction.user.id) != self.user_id:
                return await interaction.response.send_message(
                    "This isn't your menu.", ephemeral=True
                )
            self.tab = tab_id
            if tab_id != "stash":
                self.selected_recipe = _recipes_for_tab(tab_id)[0]
                self.selected_fuel_tier = int(
                    REFINERY_RECIPES[self.selected_recipe]["min_fuel_tier"]
                )
            self.status_banner = None
            await self.refresh_state()
            self.rebuild_components()
            await interaction.response.edit_message(embed=await self.format_embed(), view=self)

        return _cb

    async def on_refresh(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        await self.refresh_state()
        self.rebuild_components()
        await interaction.response.edit_message(embed=await self.format_embed(), view=self)

    async def on_start(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        await interaction.response.send_modal(RefineQtyModal(self))

    async def on_start_max(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        await self.refresh_state()
        qty = calc_max_refinery_qty(self.selected_recipe, self.selected_fuel_tier, self.user_data)
        if qty < 1:
            self.status_banner = "❌ Not enough materials or fuel."
        else:
            ok, msg = await start_refinery_job(
                self.user_id, self.selected_recipe, qty, self.selected_fuel_tier
            )
            await self.refresh_state()
            self.status_banner = ("✅ " if ok else "❌ ") + msg
        self.rebuild_components()
        await interaction.response.edit_message(embed=await self.format_embed(), view=self)

    async def on_claim_ready(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        count, outputs = await claim_all_ready_jobs(self.user_id, machine="refinery")
        await self.refresh_state()
        if count > 0:
            summary = ", ".join(
                f"{amt:,}x {get_item_display_name(k)}" for k, amt in outputs.items()
            )
            self.status_banner = f"✅ Claimed {summary}."
        else:
            self.status_banner = "No completed jobs to claim."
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
                "No running jobs to cancel.", ephemeral=True
            )

        if len(running) == 1:
            ok, msg, _, _ = await cancel_industrial_job(self.user_id, running[0]["id"])
            await self.refresh_state()
            self.status_banner = ("🛑 " if ok else "❌ ") + msg
            self.rebuild_components()
            return await interaction.response.edit_message(
                embed=await self.format_embed(), view=self
            )

        default_slot = int(running[0]["slot_idx"]) + 1
        await interaction.response.send_modal(CancelSlotModal(self, default_slot))

    async def format_embed(self) -> discord.Embed:
        now = time.time()
        max_slots = get_refinery_slots(self.refinery_tier)
        embed = discord.Embed(title="🏭 Compound Refinery", color=discord.Color.orange())
        if self.status_banner:
            embed.description = self.status_banner

        if self.jobs:
            slot_lines = []
            for job in self.jobs:
                r = REFINERY_RECIPES.get(job["recipe_id"])
                r_name = r["name"] if r else job["recipe_id"]
                prog = calc_job_progress(job, now=now)
                slot_num = int(job["slot_idx"]) + 1
                if prog["is_done"]:
                    slot_lines.append(
                        f"**Slot {slot_num}**: {job['qty']:,}x {r_name} — ✅ **Ready**"
                    )
                else:
                    slot_lines.append(
                        f"**Slot {slot_num}**: {job['qty']:,}x {r_name} — "
                        f"<t:{int(job['ends_at'])}:R> "
                        f"({prog['completed_units']}/{job['qty']})"
                    )
            embed.add_field(
                name="Active Jobs",
                value="\n".join(slot_lines),
                inline=False,
            )
        else:
            embed.add_field(
                name="Active Jobs",
                value="Idle",
                inline=False,
            )

        if self.tab == "stash":
            currencies = self.user_data.get("currencies") or {}
            groups = [
                ("Refinery Fuels", "refinery_fuel"),
                ("Clover Fuels", "autoroll_fuel"),
                ("Depleted Fuels", "depleted_fuel"),
                ("Compounds", "compound"),
            ]
            for title, cat in groups:
                lines = [
                    f"{info['name']}: **{int(currencies[k]):,}**"
                    for k, info in ITEM_DATA.items()
                    if info.get("category") == cat and int(currencies.get(k, 0)) > 0
                ]
                embed.add_field(
                    name=title,
                    value="\n".join(lines) if lines else "None",
                    inline=True,
                )
        else:
            recipe = REFINERY_RECIPES[self.selected_recipe]
            batch = calc_refinery_batch(self.selected_recipe, 1, self.selected_fuel_tier)

            in_lines = []
            for item_key, need in recipe["input"].items():
                have = await get_item_count(self.user_id, item_key, user_obj=self.user_data)
                mark = "✅" if have >= need else "❌"
                in_lines.append(f"{mark} {get_item_display_name(item_key)}: {have:,}/{need:,}")

            fuel_id = batch["fuel_id"]
            fuel_have = int((self.user_data.get("currencies") or {}).get(fuel_id, 0))
            fuel_mark = "✅" if fuel_have >= batch["fuel_cost"] else "❌"
            in_lines.append(
                f"{fuel_mark} {REFINERY_FUEL_TIERS[self.selected_fuel_tier]['name']}: "
                f"{fuel_have:,}/{batch['fuel_cost']:,}"
            )

            out_lines = [
                f"{amt:,}x {get_item_display_name(k)}" for k, amt in recipe["output"].items()
            ]
            locked = self.refinery_tier < int(recipe["refinery_tier"])
            lock_note = f"\n🔒 Requires Refinery Tier {recipe['refinery_tier']}" if locked else ""
            max_qty = calc_max_refinery_qty(
                self.selected_recipe, self.selected_fuel_tier, self.user_data
            )
            max_note = f"\n**Max:** {max_qty:,}" if not locked else ""
            embed.add_field(
                name=f"{recipe['name']} (Tier {recipe['refinery_tier']})",
                value=(
                    f"**Output:** {', '.join(out_lines)}\n"
                    f"**Time:** `{format_duration(batch['unit_seconds'])}` per batch "
                    f"(`{int(batch['speed_mult'])}x` speed • Min T{recipe['min_fuel_tier']} Fuel)"
                    f"{max_note}{lock_note}"
                ),
                inline=False,
            )
            embed.add_field(name="Cost", value="\n".join(in_lines), inline=False)

        embed.set_footer(
            text=f"Refinery T{self.refinery_tier} • Slots {len(self.jobs)}/{max_slots}"
        )
        return embed


class RefineryCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="refinery", description="Refine compounds and Clover Fuel")
    async def refinery(self, interaction: discord.Interaction):
        user_id = str(interaction.user.id)
        user = await ensure_user(user_id)
        bonuses = await get_upgrade_effect(user_id, user_obj=user)
        ref_tier = int(bonuses.get("refinery_tier", 0))
        if ref_tier < 1:
            return await interaction.response.send_message(
                "Unlock **Compound Refinery** in `/upgrades` first.", ephemeral=True
            )

        jobs = await db.get_industrial_jobs(user_id, machine="refinery")
        view = RefineryView(user_id, user, jobs, ref_tier)
        embed = await view.format_embed()
        await interaction.response.send_message(embed=embed, view=view)


async def setup(bot):
    await bot.add_cog(RefineryCommand(bot))
