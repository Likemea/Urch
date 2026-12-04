# systems/bot/commands/txt2img.py
import discord
from discord import app_commands
from discord.ext import commands

from systems.ai.catalog import DEFAULT_IMAGE_MODEL, catalog, is_model_healthy
from systems.ai.functions.image_gen import generate_image
from systems.ai.providers import IMAGE_MODELS
from systems.bot.safeguard import check_safeguard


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

    @app_commands.command(name="txt2img", description="Generate an image via Pollinations")
    @app_commands.describe(
        prompt="Description of the image",
        model="AI model to use",
        width="Width of the image",
        height="Height of the image",
        seed="Seed for reproducible results (-1 for random)",
        enhance="Urch prompt enhancement",
    )
    @app_commands.autocomplete(model=_image_model_autocomplete)
    async def txt2img(
        self,
        interaction: discord.Interaction,
        prompt: str,
        model: str = DEFAULT_IMAGE_MODEL,
        width: app_commands.Range[int, 128, 1024] = 512,
        height: app_commands.Range[int, 128, 1024] = 512,
        seed: int = -1,
        enhance: bool = False,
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
            resolved = catalog.resolve_image_entry(model)
            file = await generate_image(
                prompt=prompt,
                model=resolved["id"],
                width=width,
                height=height,
                seed=seed,
                enhance=enhance,
                user_id=user_id,
                feature="txt2img",
            )

            if file:
                embed = discord.Embed(title="🎨 Image Result", color=discord.Color.purple())
                embed.add_field(name="Prompt", value=f"**{prompt}**", inline=False)
                embed.add_field(name="Model", value=f"**{resolved['disp']}**", inline=False)

                footer_parts = [f"{width}x{height}", f"seed: {seed}"]
                if enhance:
                    footer_parts.append("enhanced")

                embed.set_footer(text=" | ".join(footer_parts))
                embed.set_image(url=f"attachment://{file.filename}")
                await interaction.followup.send(embed=embed, file=file)
            else:
                await interaction.followup.send(
                    "❌ Failed to generate image. Please try again later.", ephemeral=True
                )

        except Exception as e:
            await interaction.followup.send(f"❌ Error: {str(e)}", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Txt2ImgCommand(bot))
