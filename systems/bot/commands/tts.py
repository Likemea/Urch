# systems/bot/commands/tts.py
import discord
from discord import app_commands
from discord.ext import commands

from systems.ai.catalog import catalog, is_model_healthy
from systems.ai.devlog import ai_request_context, log_request_start
from systems.ai.functions.audio_gen import DEFAULT_MODEL, DEFAULT_VOICE, generate_audio
from systems.bot.safeguard import check_safeguard
from systems.game.utils import get_user_ai_params

VOICES = [
    ("Nova (Female, warm & natural)", "nova"),
    ("Alloy (Neutral, balanced)", "alloy"),
    ("Echo (Male, clear)", "echo"),
    ("Fable (British accent)", "fable"),
    ("Onyx (Male, deep & authoritative)", "onyx"),
    ("Shimmer (Female, expressive)", "shimmer"),
]


async def _tts_model_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    query = (current or "").lower()
    choices: list[app_commands.Choice[str]] = []
    for model_id, info in catalog.get_tts_models().items():
        if not is_model_healthy(info):
            continue
        disp = info.get("disp", model_id)
        if query and query not in model_id.lower() and query not in disp.lower():
            continue
        choices.append(app_commands.Choice(name=f"{disp} ({model_id})"[:100], value=model_id))
        if len(choices) >= 25:
            break
    return choices


class TTSCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="tts",
        description="Turn text into speech",
    )
    @app_commands.describe(
        text="The text message to turn into speech",
        voice="The voice to use for speech",
        speed="Speaker speed (0.25 to 4.0, default 1.0)",
        model="TTS model to use",
    )
    @app_commands.choices(voice=[app_commands.Choice(name=name, value=val) for name, val in VOICES])
    @app_commands.autocomplete(model=_tts_model_autocomplete)
    async def tts(
        self,
        interaction: discord.Interaction,
        text: str,
        voice: str | None = None,
        speed: app_commands.Range[float, 0.25, 4.0] = 1.0,
        model: str | None = None,
    ):
        user_id = str(interaction.user.id)
        rl = getattr(self.bot, "rate_limiter", None)
        if rl:
            allowed, wait_time, reason = rl.check(user_id, tier="light")
            if not allowed:
                msg = (
                    reason
                    if wait_time <= 0
                    else f"⏳ Slow down! {reason} Try again in {wait_time:.1f}s."
                )
                await interaction.response.send_message(msg, ephemeral=True)
                return

        await interaction.response.defer(thinking=True)

        clean_text = text.strip()
        if not clean_text:
            await interaction.followup.send(
                "❌ Please provide text to convert to speech.", ephemeral=True
            )
            return

        with ai_request_context(
            user_id=user_id,
            guild_id=getattr(interaction.guild, "id", None),
            channel_id=getattr(interaction.channel, "id", None),
        ):
            log_request_start(
                feature="tts",
                user_id=user_id,
                guild_id=getattr(interaction.guild, "id", None),
                channel_id=getattr(interaction.channel, "id", None),
                prompt=clean_text,
            )
            safeguard_func = getattr(self.bot, "check_safeguard", check_safeguard)
            try:
                safeguard_result = await safeguard_func([], clean_text, "")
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
            except Exception as e:
                print(f"[tts] Safeguard check error: {e}")

            try:
                user_params = await get_user_ai_params(user_id)
                saved_voice = user_params.get("tts_voice", "Auto")
                eff_voice = (
                    voice
                    if voice
                    else (saved_voice if saved_voice and saved_voice != "Auto" else DEFAULT_VOICE)
                )
                saved_model = user_params.get("tts_model", "Auto")
                eff_model = (
                    model
                    if model
                    else (saved_model if saved_model and saved_model != "Auto" else DEFAULT_MODEL)
                )
                resolved = catalog.resolve_tts_entry(eff_model)
                file = await generate_audio(
                    input_text=clean_text,
                    voice=eff_voice,
                    speed=speed,
                    model=resolved["id"],
                    user_id=user_id,
                    feature="tts",
                )

                if file:
                    preview = clean_text if len(clean_text) <= 100 else f"{clean_text[:97]}..."
                    embed = discord.Embed(
                        title="🎙️ Speech",
                        description=f"**Text:** {preview}",
                        color=discord.Color.teal(),
                    )
                    embed.add_field(name="Voice", value=eff_voice, inline=True)
                    embed.add_field(name="Speed", value=f"{speed}x", inline=True)
                    embed.add_field(name="Model", value=resolved["disp"], inline=True)

                    await interaction.followup.send(embed=embed, file=file)
                else:
                    await interaction.followup.send(
                        "❌ Failed to generate speech. Please try again later.",
                        ephemeral=True,
                    )
            except Exception as e:
                await interaction.followup.send(f"❌ Error: {str(e)}", ephemeral=True)


async def setup(bot):
    await bot.add_cog(TTSCommand(bot))
