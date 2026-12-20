# systems/bot/commands/ask.py
import time

import discord
from discord import app_commands
from discord.ext import commands

from systems.ai.devlog import ai_request_context, log_reply, log_request_start
from systems.ai.prompts import attach_turn_context, build_system_message, build_turn_context
from systems.ai.providers import FALLBACK_MODEL_KEY, MODELS, call_provider
from systems.bot.safeguard import check_safeguard, evaluate_safeguard, is_unsafe_verdict
from systems.game.utils import get_user_ai_params

NO_MENTIONS = discord.AllowedMentions.none()


async def generate_response(prompt, user_id, *, user=None, channel=None, guild=None):
    user_params = {}
    if user_id is not None:
        try:
            user_params = await get_user_ai_params(str(user_id)) or {}
        except Exception:
            user_params = {}

    is_dm = isinstance(channel, discord.DMChannel)
    user_name = getattr(user, "display_name", None) or getattr(user, "name", None)
    system_msg = build_system_message(enabled_tools=[], mode="ask")
    turn_ctx = build_turn_context(
        user_name=user_name if isinstance(user_name, str) else None,
        is_dm=is_dm,
        guild_name=getattr(guild, "name", None) if guild else None,
        channel_name=getattr(channel, "name", None) if channel else None,
        member_count=getattr(guild, "member_count", None) if guild else None,
        user_persona=user_params.get("user_persona", ""),
        ai_persona=user_params.get("ai_persona", ""),
        mode="ask",
    )

    messages = [
        system_msg,
        attach_turn_context({"role": "user", "content": prompt}, turn_ctx),
    ]

    payload = {
        "messages": messages,
        "temperature": 1,
        "max_completion_tokens": 4096,
    }

    t0 = time.perf_counter()
    try:
        data, model_used = await call_provider(
            FALLBACK_MODEL_KEY,
            payload,
            feature="ask",
            user_id=str(user_id) if user_id is not None else None,
        )
        response = data["choices"][0]["message"]["content"].strip()
        log_reply(
            model_id=str(model_used or MODELS[FALLBACK_MODEL_KEY]["id"]),
            status="ok",
            response_text=response,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )
        return response
    except Exception as e:
        log_reply(
            model_id=MODELS[FALLBACK_MODEL_KEY]["id"],
            status="error",
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            error=str(e),
        )
        return f"⚠️ Unexpected error: {str(e)}"


def _format_safeguard_block(result: dict) -> str:
    verdict = str(result.get("verdict", "unsafe_input")).lower()
    reason = result.get("reasoning", "No specific reason provided.")
    policy = result.get("violated_policy", "General Safety Policy")
    return (
        f"🛡️ **Safeguard Block ({verdict})**\n"
        f"- **Reason**: {reason}\n"
        f"- **Violated Policy**: {policy}"
    )


class AskCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="ask", description="Ask Urch a question")
    @app_commands.describe(prompt="Your prompt")
    async def prompt(self, interaction: discord.Interaction, prompt: str):
        user_id = str(interaction.user.id)
        rl = getattr(self.bot, "rate_limiter", None)
        if rl:
            ask_model_id = MODELS[FALLBACK_MODEL_KEY]["id"]
            allowed, wait_time, reason = rl.check(user_id, model_id=ask_model_id)
            if not allowed:
                msg = (
                    reason
                    if wait_time <= 0
                    else f"⏳ Slow down! {reason} Try again in {wait_time:.1f}s."
                )
                await interaction.response.send_message(msg, ephemeral=True)
                return

        await interaction.response.defer(thinking=True)

        with ai_request_context(
            user_id=user_id,
            guild_id=getattr(interaction.guild, "id", None),
            channel_id=getattr(interaction.channel, "id", None),
        ):
            log_request_start(
                feature="ask",
                user_id=user_id,
                guild_id=getattr(interaction.guild, "id", None),
                channel_id=getattr(interaction.channel, "id", None),
                prompt=prompt,
            )
            safeguard_func = getattr(self.bot, "check_safeguard", check_safeguard)
            pre_result = await evaluate_safeguard(safeguard_func, [], prompt, "", fail_closed=False)
            if is_unsafe_verdict(pre_result):
                await interaction.followup.send(
                    _format_safeguard_block(pre_result), allowed_mentions=NO_MENTIONS
                )
                return

            response = await generate_response(
                prompt,
                user_id,
                user=interaction.user,
                channel=interaction.channel,
                guild=interaction.guild,
            )

            safeguard_result = await evaluate_safeguard(
                safeguard_func, [], prompt, response, fail_closed=False
            )
            if is_unsafe_verdict(safeguard_result):
                await interaction.followup.send(
                    _format_safeguard_block(safeguard_result), allowed_mentions=NO_MENTIONS
                )
                return

            if len(response) > 1900:
                chunks = [response[i : i + 1900] for i in range(0, len(response), 1900)]
                for chunk in chunks:
                    await interaction.followup.send(chunk, allowed_mentions=NO_MENTIONS)
            else:
                await interaction.followup.send(response, allowed_mentions=NO_MENTIONS)


async def setup(bot):
    await bot.add_cog(AskCommand(bot))
