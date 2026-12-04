# Urch/commands/leaderboard.py
from typing import Optional, List, Any
import discord
from discord import app_commands
from discord.ext import commands

from systems.game.utils import get_upgrade_effect, format_number
from systems.core import database
from systems.core.database import db
from systems.game.raritylist import RARITIES


class LeaderboardView(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=180)
        self.bot = bot
        self.category = "luck"
        self.page = 0
        self.entries_per_page = 10
        self.update_buttons_sync()

    def update_buttons_sync(self):
        """Updates just the visual style of category buttons"""
        for child in self.children:
            if hasattr(child, "label") and child.label:
                if "Most Luck" in child.label:
                    child.style = (
                        discord.ButtonStyle.success
                        if self.category == "luck"
                        else discord.ButtonStyle.primary
                    )
                elif "Most Rolls" in child.label:
                    child.style = (
                        discord.ButtonStyle.success
                        if self.category == "rolls"
                        else discord.ButtonStyle.primary
                    )
                elif "Best Rarity" in child.label:
                    child.style = (
                        discord.ButtonStyle.success
                        if self.category == "rarity"
                        else discord.ButtonStyle.primary
                    )
                elif "Most Discovered" in child.label:
                    child.style = (
                        discord.ButtonStyle.success
                        if self.category == "discovered"
                        else discord.ButtonStyle.primary
                    )

    async def update_buttons_async(self, max_pages: Optional[int] = None):
        """Updates enabled/disabled state of pagination buttons"""
        if max_pages is None:
            max_pages = await self.get_max_pages()
        for child in self.children:
            if getattr(child, "label", "") == "◀":
                child.disabled = max_pages <= 1
            elif getattr(child, "label", "") == "▶":
                child.disabled = max_pages <= 1
        self.update_buttons_sync()

    # Category switchers
    @discord.ui.button(label="🍀 Most Luck", style=discord.ButtonStyle.primary, row=0)
    async def show_luck(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.category = "luck"
        self.page = 0
        data = await self.get_leaderboard_data()
        max_pages = max(1, (len(data) + self.entries_per_page - 1) // self.entries_per_page)
        await self.update_buttons_async(max_pages=max_pages)
        await interaction.response.edit_message(embed=await self.format_page(data=data), view=self)

    @discord.ui.button(label="🎰 Most Rolls", style=discord.ButtonStyle.primary, row=0)
    async def show_rolls(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.category = "rolls"
        self.page = 0
        data = await self.get_leaderboard_data()
        max_pages = max(1, (len(data) + self.entries_per_page - 1) // self.entries_per_page)
        await self.update_buttons_async(max_pages=max_pages)
        await interaction.response.edit_message(embed=await self.format_page(data=data), view=self)

    @discord.ui.button(label="💎 Best Rarity", style=discord.ButtonStyle.primary, row=0)
    async def show_rarity(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.category = "rarity"
        self.page = 0
        data = await self.get_leaderboard_data()
        max_pages = max(1, (len(data) + self.entries_per_page - 1) // self.entries_per_page)
        await self.update_buttons_async(max_pages=max_pages)
        await interaction.response.edit_message(embed=await self.format_page(data=data), view=self)

    @discord.ui.button(label="📋 Most Discovered", style=discord.ButtonStyle.primary, row=0)
    async def show_discovered(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.category = "discovered"
        self.page = 0
        data = await self.get_leaderboard_data()
        max_pages = max(1, (len(data) + self.entries_per_page - 1) // self.entries_per_page)
        await self.update_buttons_async(max_pages=max_pages)
        await interaction.response.edit_message(embed=await self.format_page(data=data), view=self)

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary, row=1)
    async def previous_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        data = await self.get_leaderboard_data()
        max_pages = max(1, (len(data) + self.entries_per_page - 1) // self.entries_per_page)
        self.page = (self.page - 1) % max_pages
        await self.update_buttons_async(max_pages=max_pages)
        await interaction.response.edit_message(embed=await self.format_page(data=data), view=self)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary, row=1)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        data = await self.get_leaderboard_data()
        max_pages = max(1, (len(data) + self.entries_per_page - 1) // self.entries_per_page)
        self.page = (self.page + 1) % max_pages
        await self.update_buttons_async(max_pages=max_pages)
        await interaction.response.edit_message(embed=await self.format_page(data=data), view=self)

    async def get_leaderboard_data(self, target_db: Optional[Any] = None) -> List[tuple]:
        """
        Fetches all data in 3 bulk queries instead of N+1 queries
        Returns sorted list of (user_id, value)
        """
        leaderboard_data = []
        rarity_map = {name: i for i, (name, _, _) in enumerate(RARITIES)}

        active_db = target_db
        if active_db is None:
            bot_db = getattr(self.bot, "db", None)
            if isinstance(bot_db, database.Database):
                active_db = bot_db
            elif bot_db is not None and "db" in getattr(self.bot, "__dict__", {}):
                active_db = bot_db
            else:
                active_db = getattr(database, "db", db)

        await active_db._check_conn()
        async with active_db._lock:
            async with active_db.conn.execute(
                "SELECT user_id, roll_count, highscore, luck_multi, max_luck, clover_multi, clovers_earned, luck_override, pit_luck FROM users"
            ) as cursor:
                users_rows = await cursor.fetchall()
                users_map = {
                    r[0]: {
                        "roll_count": r[1],
                        "highscore": r[2],
                        "luck_multi": r[3],
                        "max_luck": r[4],
                        "clover_multi": r[5],
                        "clovers_earned": r[6],
                        "luck_override": r[7],
                        "pit_luck": r[8] if r[8] is not None else 0.0,
                    }
                    for r in users_rows
                }

            async with active_db.conn.execute(
                "SELECT user_id, category, upgrade_key, tier FROM user_upgrades"
            ) as cursor:
                upgrades_rows = await cursor.fetchall()
                upgrades_map = {}
                for uid, cat, key, tier in upgrades_rows:
                    upgrades_map.setdefault(uid, {}).setdefault(cat, {})[key] = tier

            async with active_db.conn.execute(
                "SELECT user_id, item_name FROM user_inventory WHERE discovered = 1"
            ) as cursor:
                inv_rows = await cursor.fetchall()
                discovered_map = {}
                for uid, item in inv_rows:
                    if uid not in discovered_map:
                        discovered_map[uid] = {}
                    discovered_map[uid][item] = True

        for user_id, data in users_map.items():
            val = 0

            if self.category == "luck":
                user_obj = {
                    "upgrades": upgrades_map.get(user_id, {}),
                    "discovered": discovered_map.get(user_id, {}),
                    "luck_multi": data["luck_multi"],
                    "max_luck": data["max_luck"],
                    "highscore": data["highscore"],
                    "clover_multi": data["clover_multi"],
                    "clovers_earned": data["clovers_earned"],
                    "roll_count": data["roll_count"],
                    "luck_override": data["luck_override"],
                    "pit_luck": data["pit_luck"],
                }

                if data.get("luck_override") is not None:
                    total_luck = float(data["luck_override"])
                else:
                    bonuses = await get_upgrade_effect(user_id, user_obj=user_obj)
                    base = data["luck_multi"]
                    total_luck = (base + bonuses["luck_bonus"]) * bonuses["exp_bonus"]
                val = total_luck

            elif self.category == "rolls":
                val = data["roll_count"]

            elif self.category == "rarity":
                highscore = data["highscore"]
                val = rarity_map.get(highscore, -1)

            elif self.category == "discovered":
                val = len(discovered_map.get(user_id, {}))

            leaderboard_data.append((user_id, val))

        leaderboard_data.sort(key=lambda x: x[1], reverse=True)
        return leaderboard_data

    async def get_max_pages(
        self, data: Optional[List[tuple]] = None, target_db: Optional[Any] = None
    ) -> int:
        if data is None:
            data = await self.get_leaderboard_data(target_db=target_db)
        return max(1, (len(data) + self.entries_per_page - 1) // self.entries_per_page)

    async def format_page(
        self, data: Optional[List[tuple]] = None, target_db: Optional[Any] = None
    ) -> discord.Embed:
        if data is None:
            data = await self.get_leaderboard_data(target_db=target_db)
        max_pages = max(1, (len(data) + self.entries_per_page - 1) // self.entries_per_page)

        start_idx = self.page * self.entries_per_page
        end_idx = min(start_idx + self.entries_per_page, len(data))

        if self.category == "luck":
            color, title, value_name = discord.Color.green(), "🏆 Luck Leaderboard", "🍀"
        elif self.category == "rolls":
            color, title, value_name = discord.Color.blue(), "🏆 Rolls Leaderboard", "🎰"
        elif self.category == "discovered":
            color, title, value_name = discord.Color.gold(), "🏆 Discovery Leaderboard", "📋"
        else:
            color, title, value_name = discord.Color.purple(), "🏆 Rarity Leaderboard", "💎"

        embed = discord.Embed(title=title, color=color)

        if not data:
            embed.description = "No data available yet. Start rolling with `/roll`!"
        else:
            leaderboard_text = ""
            for i in range(start_idx, end_idx):
                user_id, value = data[i]
                rank = i + 1

                try:
                    user = self.bot.get_user(int(user_id))
                    display_name = user.display_name if user else f"<@{user_id}>"
                except:
                    display_name = f"<@{user_id}>"

                if self.category == "luck":
                    formatted_value = format_number(value)
                elif self.category == "rolls":
                    formatted_value = f"{int(value):,}"
                elif self.category == "discovered":
                    formatted_value = str(int(value))
                else:
                    formatted_value = RARITIES[int(value)][0] if value != -1 else "None"

                medal = (
                    "🥇 "
                    if rank == 1
                    else "🥈 "
                    if rank == 2
                    else "🥉 "
                    if rank == 3
                    else f"#{rank} "
                )

                if self.category == "discovered":
                    leaderboard_text += (
                        f"\n**{medal}{display_name}**, [{int(value)}/{len(RARITIES)}]\n"
                    )
                else:
                    leaderboard_text += (
                        f"\n**{medal}{display_name}** - {value_name} **{formatted_value}**\n"
                    )

            embed.description = leaderboard_text

        embed.set_footer(text=f"Page {self.page + 1}/{max_pages} • {len(data)} total players")
        return embed


class LeaderboardCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="leaderboard", description="View the top players")
    async def leaderboard(self, interaction: discord.Interaction):
        await interaction.response.defer()
        view = LeaderboardView(self.bot)
        data = await view.get_leaderboard_data()
        max_pages = max(1, (len(data) + view.entries_per_page - 1) // view.entries_per_page)
        await view.update_buttons_async(max_pages=max_pages)
        embed = await view.format_page(data=data)
        await interaction.followup.send(embed=embed, view=view)


async def setup(bot):
    await bot.add_cog(LeaderboardCommand(bot))
