# systems/bot/tasks.py
"""Periodic background loops for catalog sync, autorolls, and database backups."""

from __future__ import annotations

from discord.ext import tasks

from systems.ai.catalog import catalog
from systems.ai.providers import refresh_catalog
from systems.core.backup import backup_database
from systems.core.database import db
from systems.game.biomes import check_and_advance_biome
from systems.game.utils import log_biome_event, log_rare_roll, process_autorolls

_bot = None


@tasks.loop(minutes=10)
async def catalog_refresh_loop():
    try:
        ok = await refresh_catalog()
        if ok:
            summary = catalog.get_health_summary()
            print(
                f"[Catalog] Synced live Pollinations models: "
                f"{summary['text_pollinations']} text, {summary['image']} image, "
                f"{summary['audio']} audio, {summary['decision']} decision."
            )
    except Exception as e:
        print(f"[Catalog] Refresh loop error: {e}")


@tasks.loop(seconds=10)
async def autoroll_heartbeat():
    if _bot is None:
        return
    try:
        new_biome = check_and_advance_biome()
        if new_biome:
            await log_biome_event(_bot, new_biome)

        active_ids = await db.get_active_rollers()
        if not active_ids:
            return

        rare_hits = await process_autorolls(active_ids)

        for user_id, rarity_name, one_in, total_luck in rare_hits:
            try:
                user = _bot.get_user(int(user_id))
                if not user:
                    user = await _bot.fetch_user(int(user_id))

                if user:
                    await log_rare_roll(_bot, user, rarity_name, one_in, total_luck)

                await db.add_rare_hit(user_id, rarity_name, one_in, total_luck)
            except Exception as e:
                print(f"[Autoroll] Failed to log rare roll for {user_id}: {e}")

    except Exception as e:
        print(f"[Autoroll] Heartbeat error: {e}")


@autoroll_heartbeat.before_loop
async def _before_autoroll():
    if _bot is not None:
        await _bot.wait_until_ready()


@tasks.loop(hours=24)
async def db_backup_loop():
    try:
        path = await backup_database()
        if path:
            print(f"[Backup] Database backed up to {path}")
    except Exception as e:
        print(f"[Backup] Failed: {e}")


def start_background_tasks(bot) -> None:
    """Bind `bot` and start all periodic background loops."""
    global _bot
    _bot = bot
    catalog_refresh_loop.start()
    autoroll_heartbeat.start()
    db_backup_loop.start()


def cancel_background_tasks() -> None:
    """Cancel all running background loops cleanly on shutdown."""
    for loop in (catalog_refresh_loop, autoroll_heartbeat, db_backup_loop):
        loop.cancel()
