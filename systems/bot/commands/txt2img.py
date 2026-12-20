# systems/bot/commands/txt2img.py
import discord
from discord import app_commands
from discord.ext import commands

from systems.ai.catalog import DEFAULT_IMAGE_MODEL, catalog, is_model_healthy
from systems.ai.devlog import ai_request_context, log_request_start
from systems.ai.functions.image_gen import (
    VALID_NANO_BANANA_ASPECT_RATIOS,
    aspect_ratio_to_dims,
    generate_image,
)
from systems.ai.providers import IMAGE_MODELS
from systems.ai.quota import compute_quota, format_exhausted_notice
from systems.ai.usage import usage_tracker
from systems.bot.safeguard import check_safeguard
from systems.game.utils import get_user_ai_params


async def _image_model_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    query = (current or "").lower()
    choices: list[app_commands.Choice[str]] = []
    for key, info in IMAGE_MODELS.items():
        if not is_model_healthy(info):
            continue
        disp = info.get("disp", key)
        canonical = info.get("id", key)
        if (
            query
            and query not in key.lower()
            and query not in disp.lower()
            and query not in canonical.lower()
        ):
            continue
        label = f"{disp} ({key})"
        choices.append(app_commands.Choice(name=label[:100], value=key))
        if len(choices) >= 25:
            break
    return choices


class Txt2ImgCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="txt2img", description="Generate an image")
    @app_commands.describe(
        prompt="Description of the image",
        model="Urch model to use",
        width="Width of the image",
        height="Height of the image",
        seed="Seed for reproducible results (-1 for random)",
        enhance="Urch prompt enhancement",
        aspect_ratio="Aspect ratio (Nano Banana models only)",
    )
    @app_commands.choices(
        aspect_ratio=[app_commands.Choice(name=r, value=r) for r in VALID_NANO_BANANA_ASPECT_RATIOS]
    )
    @app_commands.autocomplete(model=_image_model_autocomplete)
    async def txt2img(
        self,
        interaction: discord.Interaction,
        prompt: str,
        model: str | None = None,
        width: app_commands.Range[int, 128, 1024] | None = None,
        height: app_commands.Range[int, 128, 1024] | None = None,
        seed: int = -1,
        enhance: bool = False,
        aspect_ratio: app_commands.Choice[str] | None = None,
    ):
        user_id = str(interaction.user.id)
        rl = getattr(self.bot, "rate_limiter", None)
        if rl:
            allowed, wait_time, reason = rl.check(user_id, tier="medium")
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
                feature="txt2img",
                user_id=user_id,
                guild_id=getattr(interaction.guild, "id", None),
                channel_id=getattr(interaction.channel, "id", None),
                prompt=prompt,
            )
            safeguard_func = getattr(self.bot, "check_safeguard", check_safeguard)
            try:
                safeguard_result = await safeguard_func([], prompt, "")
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
                print(f"[txt2img] Safeguard check error: {e}")

            try:
                user_params = await get_user_ai_params(user_id)
                saved_model = user_params.get("image_model", "Auto")
                chosen_model = (
                    model
                    if model
                    else (
                        saved_model
                        if saved_model and saved_model != "Auto"
                        else DEFAULT_IMAGE_MODEL
                    )
                )
                resolved = catalog.resolve_image_entry(chosen_model)
                quota_notice: str | None = None
                if resolved.get("access_tier") not in ("free", "external"):
                    user_allowed, q_status = await compute_quota.can_use_metered(user_id)
                    if not user_allowed:
                        resolved = catalog.resolve_image_entry(DEFAULT_IMAGE_MODEL)
                        quota_notice = format_exhausted_notice(
                            q_status, fallback_label=f"using {resolved['disp']}"
                        )
                    elif (
                        resolved.get("provider") == "vertex"
                        and await usage_tracker.is_vertex_capped()
                    ):
                        resolved = catalog.resolve_image_entry(DEFAULT_IMAGE_MODEL)
                        quota_notice = f"Monthly Vertex cap reached • using {resolved['disp']}"

                saved_ratio = user_params.get("image_aspect_ratio", "Auto")
                ratio_val = (
                    aspect_ratio.value
                    if aspect_ratio
                    else (saved_ratio if saved_ratio and saved_ratio != "Auto" else None)
                )
                if width is None and height is None:
                    mapped = aspect_ratio_to_dims(ratio_val)
                    eff_width, eff_height = mapped if mapped else (512, 512)
                else:
                    eff_width = width if width is not None else 512
                    eff_height = height if height is not None else 512

                file = await generate_image(
                    prompt=prompt,
                    model=resolved["id"],
                    width=eff_width,
                    height=eff_height,
                    seed=seed,
                    enhance=enhance,
                    aspect_ratio=ratio_val,
                    user_id=user_id,
                    feature="txt2img",
                )

                if file:
                    embed = discord.Embed(title="🎨 Image Result", color=discord.Color.purple())
                    embed.add_field(name="Prompt", value=f"**{prompt}**", inline=False)
                    embed.add_field(name="Model", value=f"**{resolved['disp']}**", inline=False)

                    if resolved.get("provider") == "vertex":
                        footer_parts = [ratio_val or "1:1"]
                    else:
                        footer_parts = [f"{eff_width}x{eff_height}", f"seed: {seed}"]
                        if enhance:
                            footer_parts.append("enhanced")

                    embed.set_footer(text=" | ".join(footer_parts))
                    embed.set_image(url=f"attachment://{file.filename}")
                    content = f"-# {quota_notice}" if quota_notice else None
                    await interaction.followup.send(content=content, embed=embed, file=file)
                else:
                    await interaction.followup.send(
                        "❌ Failed to generate image. Please try again later.", ephemeral=True
                    )

            except Exception as e:
                await interaction.followup.send(f"❌ Error: {str(e)}", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Txt2ImgCommand(bot))
