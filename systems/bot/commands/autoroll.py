# systems/bot/commands/autoroll.py
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from systems.game.industry import (
    calc_max_autoroll_load,
    drain_autoroll_fuel,
    format_duration,
    load_autoroll_fuel,
)
from systems.game.refineryrecipes import CLOVER_FUEL_SPECS
from systems.game.upgrades import get_autoroll_tank_seconds
from systems.game.utils import db, ensure_user, get_upgrade_effect


def _render_tank_bar(current: float, capacity: float, width: int = 10) -> str:
    if capacity <= 0:
        return "▱" * width
    ratio = max(0.0, min(1.0, current / capacity))
    filled = int(round(ratio * width))
    return ("▰" * filled) + ("▱" * (width - filled))


class LoadFuelModal(discord.ui.Modal, title="Load Clover Fuel"):
    amount = discord.ui.TextInput(
        label="Units to load",
        placeholder="e.g. 1, 6, max",
        default="1",
        required=True,
        max_length=8,
    )

    def __init__(self, view: AutorollView):
        super().__init__()
        self.ar_view = view

    async def on_submit(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.ar_view.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)

        raw = str(self.amount.value).replace(",", "").strip()
        if raw.lower() in {"max", "all"}:
            user = await ensure_user(self.ar_view.user_id)
            bonuses = await get_upgrade_effect(self.ar_view.user_id, user_obj=user)
            tank_cap = float(bonuses.get("autoroll_tank_seconds", get_autoroll_tank_seconds(0)))
            qty = calc_max_autoroll_load(self.ar_view.selected_fuel, user, tank_cap)
            if qty <= 0:
                return await interaction.response.send_message(
                    "Cannot load any more of that fuel.", ephemeral=True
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

        ok, msg = await load_autoroll_fuel(self.ar_view.user_id, self.ar_view.selected_fuel, qty)
        self.ar_view.status_banner = ("⛽ " if ok else "❌ ") + msg
        embed = await self.ar_view.refresh_and_embed()
        await interaction.response.edit_message(embed=embed, view=self.ar_view)


class AutorollFuelSelect(discord.ui.Select):
    def __init__(self, view: AutorollView, currencies: dict[str, int]):
        self.ar_view = view
        options = []
        for fid, spec in CLOVER_FUEL_SPECS.items():
            owned = int(currencies.get(fid, 0))
            bonus = (
                f"{spec['luck_mult']}x luck, +{spec['extra_rolls']} rolls"
                if spec["extra_rolls"] > 0 or spec["luck_mult"] > 1.0
                else "base speed"
            )
            options.append(
                discord.SelectOption(
                    label=f"{spec['short']} ({owned:,})"[:100],
                    value=fid,
                    description=f"{format_duration(spec['duration_seconds'])}/unit • {bonus}"[:100],
                    default=(fid == view.selected_fuel),
                )
            )
        super().__init__(
            placeholder="Select Clover Fuel...",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.ar_view.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        self.ar_view.selected_fuel = self.values[0]
        self.ar_view.status_banner = None
        embed = await self.ar_view.refresh_and_embed()
        await interaction.response.edit_message(embed=embed, view=self.ar_view)


class AutorollView(discord.ui.View):
    def __init__(
        self,
        user_id: str,
        bot,
        user_data: dict | None = None,
        tank_cap: float | None = None,
    ):
        super().__init__(timeout=240)
        self.user_id = str(user_id)
        self.bot = bot
        self.selected_fuel = "cfuel_mk1"
        self.tank_cap = (
            float(tank_cap) if tank_cap is not None else float(get_autoroll_tank_seconds(0))
        )
        self.status_banner: str | None = None
        if user_data and user_data.get("autoroll_fuel_type") in CLOVER_FUEL_SPECS:
            self.selected_fuel = user_data["autoroll_fuel_type"]
        self._rebuild(user_data or {})

    def _rebuild(self, user_data: dict):
        self.clear_items()
        currencies = user_data.get("currencies") or {}
        active = bool(user_data.get("autoroll_active", 0))
        fuel_secs = float(user_data.get("autoroll_fuel_seconds") or 0.0)
        max_load = calc_max_autoroll_load(self.selected_fuel, user_data, self.tank_cap)

        self.add_item(AutorollFuelSelect(self, currencies))

        toggle_btn = discord.ui.Button(
            label="⏹️ Stop" if active else "▶️ Start",
            style=discord.ButtonStyle.danger if active else discord.ButtonStyle.success,
            row=1,
        )
        toggle_btn.callback = self.on_toggle
        self.add_item(toggle_btn)

        load_btn = discord.ui.Button(label="⛽ Load", style=discord.ButtonStyle.primary, row=1)
        load_btn.callback = self.on_load
        self.add_item(load_btn)

        fill_btn = discord.ui.Button(
            label="⚡ Fill",
            style=discord.ButtonStyle.primary,
            disabled=(max_load < 1),
            row=1,
        )
        fill_btn.callback = self.on_fill
        self.add_item(fill_btn)

        drain_btn = discord.ui.Button(
            label="🪣 Drain",
            style=discord.ButtonStyle.secondary,
            disabled=(fuel_secs <= 0),
            row=1,
        )
        drain_btn.callback = self.on_drain
        self.add_item(drain_btn)

        refresh_btn = discord.ui.Button(label="🔄", style=discord.ButtonStyle.secondary, row=1)
        refresh_btn.callback = self.on_refresh
        self.add_item(refresh_btn)

    async def refresh_and_embed(self) -> discord.Embed:
        user_data = await ensure_user(self.user_id)
        bonuses = await get_upgrade_effect(self.user_id, user_obj=user_data)
        self.tank_cap = float(bonuses.get("autoroll_tank_seconds", get_autoroll_tank_seconds(0)))
        self._rebuild(user_data)
        return await create_autoroll_embed(
            self.user_id,
            user_data=user_data,
            status_banner=self.status_banner,
            selected_fuel=self.selected_fuel,
        )

    async def on_toggle(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)

        async with db.lock_user(self.user_id):
            user_data = await ensure_user(self.user_id)
            active = bool(user_data.get("autoroll_active", 0))
            if active:
                await db.set_autoroll_status(self.user_id, False)
                self.status_banner = "⏹️ Autoroll paused."
            else:
                fuel_secs = float(user_data.get("autoroll_fuel_seconds") or 0.0)
                if fuel_secs <= 0:
                    return await interaction.response.send_message(
                        "Fuel tank is empty. Load Clover Fuel first.", ephemeral=True
                    )
                await db.set_autoroll_status(self.user_id, True)
                self.status_banner = "▶️ Autoroll started."

        embed = await self.refresh_and_embed()
        await interaction.response.edit_message(embed=embed, view=self)

    async def on_load(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        await interaction.response.send_modal(LoadFuelModal(self))

    async def on_fill(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        user_data = await ensure_user(self.user_id)
        bonuses = await get_upgrade_effect(self.user_id, user_obj=user_data)
        self.tank_cap = float(bonuses.get("autoroll_tank_seconds", get_autoroll_tank_seconds(0)))
        qty = calc_max_autoroll_load(self.selected_fuel, user_data, self.tank_cap)
        if qty < 1:
            self.status_banner = "❌ Cannot load any more of that fuel."
        else:
            ok, msg = await load_autoroll_fuel(self.user_id, self.selected_fuel, qty)
            self.status_banner = ("⛽ " if ok else "❌ ") + msg
        embed = await self.refresh_and_embed()
        await interaction.response.edit_message(embed=embed, view=self)

    async def on_drain(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        ok, msg, _ = await drain_autoroll_fuel(self.user_id)
        self.status_banner = ("🪣 " if ok else "❌ ") + msg
        embed = await self.refresh_and_embed()
        await interaction.response.edit_message(embed=embed, view=self)

    async def on_refresh(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        self.status_banner = None
        embed = await self.refresh_and_embed()
        await interaction.response.edit_message(embed=embed, view=self)


async def create_autoroll_embed(
    user_id: str,
    user_data: dict | None = None,
    status_banner: str | None = None,
    selected_fuel: str | None = None,
) -> discord.Embed:
    if user_data is None:
        user_data = await db.get_user_data(user_id) or {}
    bonuses = await get_upgrade_effect(user_id, user_obj=user_data)
    tank_cap = float(bonuses.get("autoroll_tank_seconds", get_autoroll_tank_seconds(0)))

    active = bool(user_data.get("autoroll_active", 0))
    fuel_type = user_data.get("autoroll_fuel_type")
    fuel_secs = float(user_data.get("autoroll_fuel_seconds") or 0.0)
    spec = CLOVER_FUEL_SPECS.get(fuel_type) if fuel_type else None

    status = "🟢 ON" if active else "🔴 OFF"
    color = discord.Color.green() if active else discord.Color.red()

    embed = discord.Embed(title="⚙️ Autoroll", color=color)
    desc_lines = [f"Status: **{status}** • /10s"]
    if status_banner:
        desc_lines.append(status_banner)
    embed.description = "\n".join(desc_lines)

    bar = _render_tank_bar(fuel_secs, tank_cap)
    if spec and fuel_secs > 0:
        bonus_str = f"{spec['luck_mult']}x luck"
        if spec["extra_rolls"] > 0:
            bonus_str += f" • +{spec['extra_rolls']} rolls"
        tank_val = (
            f"{spec['name']}\n"
            f"`{bar}` **{format_duration(fuel_secs)}** / {format_duration(tank_cap)}\n"
            f"Bonus: **{bonus_str}**"
        )
    else:
        tank_val = f"`{bar}` **0s** / {format_duration(tank_cap)}"

    sel_id = selected_fuel or (fuel_type if fuel_type in CLOVER_FUEL_SPECS else "cfuel_mk1")
    max_load = calc_max_autoroll_load(sel_id, user_data, tank_cap)
    sel_short = CLOVER_FUEL_SPECS.get(sel_id, {}).get("short", sel_id)
    tank_val += f"\nMax loadable ({sel_short}): **{max_load:,}**"

    embed.add_field(name="⛽ Fuel Tank", value=tank_val, inline=False)
    embed.add_field(name="Total Rolls", value=f"{user_data.get('roll_count', 0):,}", inline=True)
    embed.add_field(name="Best Roll", value=user_data.get("highscore") or "None", inline=True)

    rare_hits = await db.get_recent_rare_hits(user_id, limit=5)
    if rare_hits:
        hits_text = ""
        for hit in rare_hits:
            rarity = hit["rarity_name"]
            try:
                dt = discord.utils.parse_time(hit["timestamp"])
                time_str = f"<t:{int(dt.timestamp())}:R>"
            except Exception:
                time_str = hit["timestamp"]
            hits_text += f"• **{rarity}** - {time_str}\n"
        embed.add_field(name="🎰 Recent Rare Hits", value=hits_text, inline=False)
    else:
        embed.add_field(name="🎰 Recent Rare Hits", value="None yet.", inline=False)

    return embed


class AutorollCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="autoroll", description="Manage autoroll and Clover Fuel tank")
    async def autoroll(self, interaction: discord.Interaction):
        user_id = str(interaction.user.id)
        user_data = await ensure_user(user_id)

        upgrades = user_data.get("upgrades", {}).get("roll", {})
        if upgrades.get("autoroll_unlock", 0) < 1:
            await interaction.response.send_message(
                "Unlock **Autoroll** in `/upgrades` first.", ephemeral=True
            )
            return

        bonuses = await get_upgrade_effect(user_id, user_obj=user_data)
        tank_cap = float(bonuses.get("autoroll_tank_seconds", get_autoroll_tank_seconds(0)))
        view = AutorollView(user_id, self.bot, user_data=user_data, tank_cap=tank_cap)
        embed = await create_autoroll_embed(
            user_id, user_data=user_data, selected_fuel=view.selected_fuel
        )
        await interaction.response.send_message(embed=embed, view=view)


async def setup(bot):
    await bot.add_cog(AutorollCommand(bot))
