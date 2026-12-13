# Urch/main.py
from systems.core import config

try:
    import uvloop

    uvloop.install()
except ImportError:
    pass

import os

import discord
from discord.ext import commands

from systems.ai.cloud_sandbox import cloud_sandbox_manager
from systems.ai.providers import close_session
from systems.bot.chat import (
    _is_long_context,
    _route_with_hints,
    build_contextual_turn_context,
    choose_model,
    generate_response,
    handle_streaming_response,
)
from systems.bot.events import (
    handle_generative_ui_callback,
    on_message,
    on_message_delete,
    on_message_edit,
    on_raw_reaction_add,
    register_events,
)
from systems.bot.messaging import (
    FAILS as fails,
)
from systems.bot.messaging import (
    NO_MENTIONS,
    edit_status,
    reply_via_status,
    send_long_message,
    send_status,
    split_message,
)
from systems.bot.messaging import (
    extract_reply_context as _extract_reply_context,
)
from systems.bot.messaging import (
    first_image_url_from_message as _first_image_url_from_message,
)
from systems.bot.tasks import cancel_background_tasks, start_background_tasks
from systems.core.database import db

__all__ = [
    "NO_MENTIONS",
    "UrchBot",
    "_extract_reply_context",
    "_first_image_url_from_message",
    "_is_long_context",
    "_route_with_hints",
    "bot",
    "build_contextual_turn_context",
    "choose_model",
    "edit_status",
    "fails",
    "generate_response",
    "handle_generative_ui_callback",
    "handle_streaming_response",
    "initialize_database",
    "load_extensions",
    "on_message",
    "on_message_delete",
    "on_message_edit",
    "on_raw_reaction_add",
    "on_ready",
    "reply_via_status",
    "send_long_message",
    "send_status",
    "split_message",
]

intents = discord.Intents.default()
intents.messages = True
intents.message_content = True
intents.reactions = True


class UrchBot(commands.Bot):
    async def setup_hook(self):
        # Runs exactly once after login (unlike on_ready, which fires on every reconnect).
        await initialize_database()
        await load_extensions()
        start_background_tasks(self)

    async def close(self):
        print("Shutting down bot and cleaning up resources...")
        cancel_background_tasks()
        try:
            paused = await cloud_sandbox_manager.pause_all_active()
            if paused:
                print(f"✅ Paused {paused} active cloud sandbox(es).")
        except Exception as e:
            print(f"Error pausing active cloud sandboxes: {e}")
        try:
            await close_session()
            print("✅ HTTP session closed.")
        except Exception as e:
            print(f"Error closing HTTP session: {e}")
        try:
            await db.close()
            print("✅ Database connection closed.")
        except Exception as e:
            print(f"Error closing database connection: {e}")
        await super().close()


bot = UrchBot(command_prefix="!", intents=intents)
register_events(bot)


async def initialize_database():
    print("Initializing SQLite database...")
    await db.initialize()
    from systems.bot.rate_limiter import rate_limiter
    from systems.bot.safeguard import check_safeguard

    bot.rate_limiter = rate_limiter
    bot.check_safeguard = check_safeguard
    print("✅ Database ready!")


async def load_extensions():
    for filename in os.listdir("./systems/bot/commands"):
        if filename.endswith(".py") and filename != "__init__.py":
            ext = f"systems.bot.commands.{filename[:-3]}"
            if ext not in bot.extensions:
                await bot.load_extension(ext)


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}!")


if __name__ == "__main__":
    bot.run(config.BOT_TOKEN)
