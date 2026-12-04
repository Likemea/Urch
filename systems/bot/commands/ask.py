# systems/bot/commands/ask.py
import discord
from discord import app_commands
from discord.ext import commands

from systems.ai.providers import FALLBACK_MODEL_KEY, MODELS, call_provider
from systems.bot.safeguard import check_safeguard


async def generate_response(prompt, user_id):
    messages = [
        {
            "role": "system",
            "content": "You are Urch, an AI assistant developed by urghan2, Likemea, and Urch AI.",
        },
        {"role": "user", "content": prompt},
    ]

    payload = {
        "messages": messages,
        "temperature": 1,
        "max_completion_tokens": 1024,
    }

    try:
        data, _ = await call_provider(
            FALLBACK_MODEL_KEY,
            payload,
            feature="ask",
            user_id=str(user_id) if user_id is not None else None,
        )
        response = data["choices"][0]["message"]["content"].strip()
        print(response)
        return response
    except Exception as e:
        return f"⚠️ Unexpected error: {str(e)}"


class AskCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="ask", description="Ask Urch something")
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
        response = await generate_response(prompt, user_id)

        safeguard_func = getattr(self.bot, "check_safeguard", check_safeguard)
        safeguard_result = await safeguard_func([], prompt, response)
        verdict = safeguard_result.get("verdict", "safe").lower()
        if verdict in ["unsafe_input", "unsafe_output", "unsafe_both"]:
            reason = safeguard_result.get("reasoning", "No specific reason provided.")
            policy = safeguard_result.get("violated_policy", "General Safety Policy")
            msg = (
                f"🛡️ **Safeguard Block ({verdict})**\n"
                f"- **Reason**: {reason}\n"
                f"- **Violated Policy**: {policy}"
            )
            await interaction.followup.send(msg)
            return

        if len(response) > 1900:
            chunks = [response[i : i + 1900] for i in range(0, len(response), 1900)]
            for chunk in chunks:
                await interaction.followup.send(chunk)
        else:
            await interaction.followup.send(response)


async def setup(bot):
    await bot.add_cog(AskCommand(bot))
