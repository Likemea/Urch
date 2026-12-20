# systems/bot/commands/analyze.py
import discord
from discord import Interaction, app_commands
from discord.ext import commands

from systems.ai.devlog import ai_request_context, log_request_start
from systems.ai.prompts import attach_turn_context, build_system_message, build_turn_context
from systems.ai.providers import call_provider
from systems.bot.safeguard import check_safeguard, evaluate_safeguard, is_unsafe_verdict
from systems.game.utils import get_user_ai_params

ANALYZE_MODEL_KEY = "qwen3.8-27b"
ANALYZE_RATE_LIMIT_ID = "qwen/qwen3.8-27b"
NO_MENTIONS = discord.AllowedMentions.none()


async def generate_analysis(
    image_url: str,
    prompt: str,
    user_id: str,
    *,
    user=None,
    channel=None,
    guild=None,
) -> str:
    user_params = {}
    if user_id is not None:
        try:
            user_params = await get_user_ai_params(str(user_id)) or {}
        except Exception:
            user_params = {}

    is_dm = isinstance(channel, discord.DMChannel)
    user_name = getattr(user, "display_name", None) or getattr(user, "name", None)
    system_msg = build_system_message(enabled_tools=[], mode="analyze")
    turn_ctx = build_turn_context(
        user_name=user_name if isinstance(user_name, str) else None,
        is_dm=is_dm,
        guild_name=getattr(guild, "name", None) if guild else None,
        channel_name=getattr(channel, "name", None) if channel else None,
        member_count=getattr(guild, "member_count", None) if guild else None,
        user_persona=user_params.get("user_persona", ""),
        ai_persona=user_params.get("ai_persona", ""),
        mode="analyze",
    )

    messages = [
        system_msg,
        attach_turn_context(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_url}},
                ],
            },
            turn_ctx,
        ),
    ]

    payload = {
        "messages": messages,
        "temperature": 0.7,
        "max_completion_tokens": 4096,
    }

    try:
        response_data, _ = await call_provider(
            ANALYZE_MODEL_KEY,
            payload,
            feature="analyze",
            user_id=str(user_id) if user_id is not None else None,
        )
        return response_data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return f"Error analyzing image: {str(e)}"


async def dispatch_analysis(interaction: Interaction, image_url: str, prompt: str, bot=None):
    user_id = str(interaction.user.id)
    safeguard_func = getattr(bot, "check_safeguard", check_safeguard) if bot else check_safeguard

    with ai_request_context(
        user_id=user_id,
        guild_id=getattr(interaction.guild, "id", None),
        channel_id=getattr(interaction.channel, "id", None),
    ):
        log_request_start(
            feature="analyze",
            user_id=user_id,
            guild_id=getattr(interaction.guild, "id", None),
            channel_id=getattr(interaction.channel, "id", None),
            prompt=prompt,
            has_image=True,
        )
        pre_result = await evaluate_safeguard(safeguard_func, [], prompt, "", fail_closed=False)
        if is_unsafe_verdict(pre_result):
            await interaction.followup.send(
                "Sorry, something went wrong. Please try again.",
                allowed_mentions=NO_MENTIONS,
            )
            return

        response = await generate_analysis(
            image_url,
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
                "Sorry, something went wrong. Please try again.",
                allowed_mentions=NO_MENTIONS,
            )
            return

        if len(response) > 1900:
            chunks = [response[i : i + 1900] for i in range(0, len(response), 1900)]
            await interaction.followup.send(chunks[0], allowed_mentions=NO_MENTIONS)
            for chunk in chunks[1:]:
                await interaction.channel.send(chunk, allowed_mentions=NO_MENTIONS)
        else:
            await interaction.followup.send(response, allowed_mentions=NO_MENTIONS)


class AnalyzeCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

        self.ctx_menu = app_commands.ContextMenu(
            name="Analyze Image", callback=self.analyze_context
        )
        self.bot.tree.add_command(self.ctx_menu)

    async def cog_unload(self):
        self.bot.tree.remove_command(self.ctx_menu.name, type=self.ctx_menu.type)

    @app_commands.command(name="analyze", description="Analyze an image with Urch")
    @app_commands.describe(
        file="The image to analyze", prompt="Specific question about the image (Optional)"
    )
    async def analyze_slash(
        self,
        interaction: discord.Interaction,
        file: discord.Attachment,
        prompt: str = "Describe this image in detail.",
    ):
        if not file.content_type or not file.content_type.startswith("image"):
            await interaction.response.send_message(
                "❌ Please upload a valid image file.", ephemeral=True
            )
            return

        rl = getattr(self.bot, "rate_limiter", None)
        if rl:
            allowed, wait_time, reason = rl.check(
                str(interaction.user.id), model_id=ANALYZE_RATE_LIMIT_ID
            )
            if not allowed:
                msg = (
                    reason
                    if wait_time <= 0
                    else f"⏳ Slow down! {reason} Try again in {wait_time:.1f}s."
                )
                await interaction.response.send_message(msg, ephemeral=True)
                return

        await interaction.response.defer(thinking=True)
        try:
            await dispatch_analysis(interaction, file.url, prompt, bot=self.bot)
        except Exception as e:
            await interaction.followup.send(f"❌ {str(e)}", allowed_mentions=NO_MENTIONS)

    async def analyze_context(self, interaction: discord.Interaction, message: discord.Message):
        if not message.attachments:
            await interaction.response.send_message("❌ No image attachment found", ephemeral=True)
            return

        attachment = message.attachments[0]
        if not attachment.content_type or not attachment.content_type.startswith("image"):
            await interaction.response.send_message("❌ attachment is not an image", ephemeral=True)
            return

        rl = getattr(self.bot, "rate_limiter", None)
        if rl:
            allowed, wait_time, reason = rl.check(
                str(interaction.user.id), model_id=ANALYZE_RATE_LIMIT_ID
            )
            if not allowed:
                msg = (
                    reason
                    if wait_time <= 0
                    else f"⏳ Slow down! {reason} Try again in {wait_time:.1f}s."
                )
                await interaction.response.send_message(msg, ephemeral=True)
                return

        default_prompt = "Describe this image in detail."

        await interaction.response.defer(thinking=True)
        try:
            await dispatch_analysis(interaction, attachment.url, default_prompt, bot=self.bot)
        except Exception as e:
            await interaction.followup.send(f"❌ {str(e)}", allowed_mentions=NO_MENTIONS)


async def setup(bot):
    await bot.add_cog(AnalyzeCommand(bot))
