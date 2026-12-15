# Urch/commands/settings.py
import discord
from discord import app_commands
from discord.ext import commands

from systems.ai.catalog import catalog, is_model_healthy
from systems.ai.functions.image_gen import VALID_NANO_BANANA_ASPECT_RATIOS
from systems.ai.quota import compute_quota, format_quota_lines
from systems.bot.commands.tts import VOICES
from systems.bot.safeguard import check_safeguard, evaluate_safeguard, is_unsafe_verdict
from systems.game.utils import (
    MODEL_LIST,
    add_new_persona,
    delete_user_persona,
    edit_existing_persona,
    equip_user_persona,
    get_user_ai_params,
    get_user_personas,
    set_user_ai_param,
)

VOICE_LABELS = {val: label.split(" (")[0] for label, val in VOICES}


def _format_text_model(model_val: str) -> str:
    if not model_val or model_val == "Auto":
        return "Auto"
    resolved = catalog.resolve_text_key(model_val) or model_val
    return MODEL_LIST.get(resolved, {}).get("disp", model_val)


def _format_image_model(model_val: str) -> str:
    if not model_val or model_val == "Auto":
        return "Auto"
    entry = catalog.image_models.get(model_val)
    if entry:
        return entry.get("disp", model_val)
    return catalog.resolve_image_entry(model_val).get("disp", model_val)


def _format_audio_model(model_val: str, models: dict) -> str:
    if not model_val or model_val == "Auto":
        return "Auto"
    entry = models.get(model_val)
    return entry.get("disp", model_val) if entry else model_val


def _format_tooling(tooling_val) -> str:
    if tooling_val in ("Auto", "True", "all", None):
        return f"All ({len(AVAILABLE_TOOLS)}/{len(AVAILABLE_TOOLS)})"
    if tooling_val in ("False", "", "none"):
        return "Disabled"
    enabled = [x.strip() for x in str(tooling_val).split(",") if x.strip()]
    return f"{len(enabled)}/{len(AVAILABLE_TOOLS)} enabled"


def build_settings_summary_embed(
    user_params: dict, *, quota_status: dict | None = None
) -> discord.Embed:
    embed = discord.Embed(title="⚙️ Settings", color=discord.Color.blurple())

    text_val = (
        f"**Model:** {_format_text_model(user_params.get('model', 'Auto'))}\n"
        f"**Reasoning:** {user_params.get('reasoning', 'none')}\n"
        f"**Tools:** {_format_tooling(user_params.get('tooling', 'Auto'))}\n"
        f"**Temp / Tokens:** {user_params.get('temperature', 0.75)} / {user_params.get('max_completion_tokens', 16384)}"
    )
    embed.add_field(name="💬 Text", value=text_val, inline=False)

    img_val = (
        f"**Model:** {_format_image_model(user_params.get('image_model', 'Auto'))}\n"
        f"**Aspect Ratio:** {user_params.get('image_aspect_ratio', 'Auto')}"
    )
    embed.add_field(name="🎨 Image", value=img_val, inline=True)

    tts_models = catalog.get_tts_models()
    stt_models = catalog.get_stt_models()
    voice_raw = user_params.get("tts_voice", "Auto")
    voice_disp = "Auto" if voice_raw == "Auto" else VOICE_LABELS.get(voice_raw, voice_raw)
    audio_val = (
        f"**TTS:** {_format_audio_model(user_params.get('tts_model', 'Auto'), tts_models)}\n"
        f"**Voice:** {voice_disp}\n"
        f"**STT:** {_format_audio_model(user_params.get('stt_model', 'Auto'), stt_models)}"
    )
    embed.add_field(name="🔊 Audio", value=audio_val, inline=True)

    active_persona = user_params.get("active_persona", "Default") or "Default"
    embed.add_field(name="🎭 Persona", value=f"**Active:** {active_persona}", inline=False)

    if quota_status is not None:
        embed.add_field(
            name="Compute Quota",
            value=format_quota_lines(quota_status, show_usd=False),
            inline=False,
        )
    return embed


async def _return_to_hub(interaction: discord.Interaction, user_id: str, bot) -> None:
    user_params = await get_user_ai_params(user_id)
    view = MainSettingsView(user_id, bot)
    embed = build_settings_summary_embed(user_params)
    if interaction.response.is_done():
        await interaction.edit_original_response(embed=embed, view=view)
    else:
        await interaction.response.edit_message(embed=embed, view=view)


class SettingsCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="settings", description="Manage Urch configurations")
    @app_commands.choices(
        action=[
            app_commands.Choice(name="View", value="view"),
            app_commands.Choice(name="Edit", value="edit"),
        ]
    )
    async def settings(self, interaction: discord.Interaction, action: str):
        if action == "view":
            await self.view_settings(interaction)
        elif action == "edit":
            await self.edit_settings(interaction)

    async def view_settings(self, interaction: discord.Interaction):
        user_params = await get_user_ai_params(str(interaction.user.id))
        quota_status = await compute_quota.get_status(str(interaction.user.id))
        embed = build_settings_summary_embed(user_params, quota_status=quota_status)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def edit_settings(self, interaction: discord.Interaction):
        user_id = str(interaction.user.id)
        user_params = await get_user_ai_params(user_id)
        view = MainSettingsView(user_id, self.bot)
        embed = build_settings_summary_embed(user_params)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


# ───────────────────────────────
# MAIN SETTINGS VIEW
# ───────────────────────────────


class MainSettingsView(discord.ui.View):
    def __init__(self, user_id, bot):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.bot = bot

    @discord.ui.button(label="Text", style=discord.ButtonStyle.primary, emoji="💬")
    async def text_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_params = await get_user_ai_params(self.user_id)
        view = TextSettingsView(self.user_id, user_params, self.bot, self)
        await view.refresh_embed(interaction)

    @discord.ui.button(label="Image", style=discord.ButtonStyle.secondary, emoji="🎨")
    async def image_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_params = await get_user_ai_params(self.user_id)
        view = ImageSettingsView(self.user_id, user_params, self.bot, self)
        await view.refresh_embed(interaction)

    @discord.ui.button(label="Audio", style=discord.ButtonStyle.secondary, emoji="🔊")
    async def audio_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_params = await get_user_ai_params(self.user_id)
        view = AudioSettingsView(self.user_id, user_params, self.bot, self)
        await view.refresh_embed(interaction)

    @discord.ui.button(label="Personas", style=discord.ButtonStyle.secondary, emoji="🎭")
    async def personas_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        personas, active_name = await get_user_personas(self.user_id)
        view = PersonasView(self.user_id, self.bot, self, personas, active_name)
        await view.refresh_embed(interaction)


# ───────────────────────────────
# PERSONA SYSTEM
# ───────────────────────────────


class PersonaSelect(discord.ui.Select):
    def __init__(self, user_id, personas, active_name):
        options = []
        for name in personas.keys():
            is_default = name == active_name
            options.append(discord.SelectOption(label=name, value=name, default=is_default))

        super().__init__(
            placeholder="Select active Persona", min_values=1, max_values=1, options=options
        )
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction):
        selected_name = self.values[0]
        if await equip_user_persona(self.user_id, selected_name):
            personas, active_name = await get_user_personas(self.user_id)
            view = PersonasView(self.user_id, interaction.client, None, personas, active_name)
            await view.refresh_embed(interaction, msg=f"✅ Equipped **{selected_name}**")
        else:
            await interaction.response.send_message("❌ Failed to equip persona.", ephemeral=True)


class PersonasView(discord.ui.View):
    def __init__(self, user_id, bot, parent_view, personas, active_name):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.bot = bot
        self.parent_view = parent_view

        self.rebuild_components(personas, active_name)

    def rebuild_components(self, personas, active_name):
        self.clear_items()

        self.add_item(PersonaSelect(self.user_id, personas, active_name))

        create_btn = discord.ui.Button(
            label="Create", style=discord.ButtonStyle.success, emoji="➕", custom_id="create_p"
        )
        create_btn.callback = self.create_callback
        self.add_item(create_btn)

        edit_btn = discord.ui.Button(
            label="Edit", style=discord.ButtonStyle.primary, emoji="📝", custom_id="edit_p"
        )
        edit_btn.callback = self.edit_callback
        self.add_item(edit_btn)

        del_btn = discord.ui.Button(
            label="Delete", style=discord.ButtonStyle.danger, emoji="🗑", custom_id="del_p"
        )
        del_btn.callback = self.delete_callback
        self.add_item(del_btn)

        back_btn = discord.ui.Button(
            label="Back", style=discord.ButtonStyle.secondary, emoji="◀", custom_id="back_p", row=2
        )
        back_btn.callback = self.back_callback
        self.add_item(back_btn)

    async def refresh_embed(self, interaction: discord.Interaction, msg=""):
        personas, active_name = await get_user_personas(self.user_id)

        desc = f"**Current Persona:** `{active_name}`\n\n"

        active_p = personas.get(active_name, {})
        u_p = active_p.get("user_persona", "None")
        a_p = active_p.get("ai_persona", "None")

        if len(u_p) > 100:
            u_p = u_p[:100] + "..."
        if len(a_p) > 100:
            a_p = a_p[:100] + "..."

        desc += f"**About You:** {u_p}\n"
        desc += f"**Instructions:** {a_p}\n\n"
        desc += "------------------\n"
        desc += "**Personas:**\n"

        for name in personas:
            icon = "✅" if name == active_name else "▪️"
            desc += f"{icon} {name}\n"

        embed = discord.Embed(
            title="🎭 Persona Manager", description=desc, color=discord.Color.gold()
        )
        if msg:
            embed.set_footer(text=msg)

        self.rebuild_components(personas, active_name)

        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            await interaction.response.edit_message(embed=embed, view=self)

    async def create_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(PersonaModal(self.user_id, mode="create", view=self))

    async def edit_callback(self, interaction: discord.Interaction):
        personas, active_name = await get_user_personas(self.user_id)
        current_persona = personas.get(active_name, {})

        u_p = current_persona.get("user_persona", "")
        a_p = current_persona.get("ai_persona", "")
        await interaction.response.send_modal(
            PersonaModal(
                self.user_id,
                mode="edit",
                view=self,
                persona_name=active_name,
                current_user_persona=u_p,
                current_ai_persona=a_p,
            )
        )

    async def delete_callback(self, interaction: discord.Interaction):
        _, active_name = await get_user_personas(self.user_id)
        if active_name == "Default":
            await interaction.response.send_message(
                "❌ Cannot delete Default persona.", ephemeral=True
            )
            return

        success = await delete_user_persona(self.user_id, active_name)
        if success:
            await self.refresh_embed(interaction, msg=f"🗑 Deleted {active_name}")
        else:
            await interaction.response.send_message(
                "❌ Could not delete (must have at least 1 persona).", ephemeral=True
            )

    async def back_callback(self, interaction: discord.Interaction):
        await _return_to_hub(interaction, self.user_id, self.bot)


class PersonaModal(discord.ui.Modal):
    def __init__(
        self, user_id, mode, view, persona_name=None, current_user_persona="", current_ai_persona=""
    ):
        self.user_id = user_id
        self.mode = mode
        self.view_obj = view
        self.target_name = persona_name

        title = "Create New Persona" if mode == "create" else f"Edit: {persona_name}"
        super().__init__(title=title)

        if mode == "create":
            self.p_name = discord.ui.TextInput(
                label="Persona Name", placeholder="My Persona", max_length=30, required=True
            )
            self.add_item(self.p_name)

        self.user_p = discord.ui.TextInput(
            label="About You",
            placeholder="I am a Python developer...",
            style=discord.TextStyle.paragraph,
            required=False,
            default=current_user_persona,
            max_length=500,
        )
        self.ai_p = discord.ui.TextInput(
            label="Custom Instructions",
            placeholder="Always reply in code blocks...",
            style=discord.TextStyle.paragraph,
            required=False,
            default=current_ai_persona,
            max_length=500,
        )

        self.add_item(self.user_p)
        self.add_item(self.ai_p)

    async def on_submit(self, interaction: discord.Interaction):
        name = self.p_name.value if self.mode == "create" else self.target_name
        user_p_val = self.user_p.value or ""
        ai_p_val = self.ai_p.value or ""

        if user_p_val.strip() or ai_p_val.strip():
            # Defer before remote safeguard evaluation so Discord's 3s interaction window doesn't expire.
            if not interaction.response.is_done():
                await interaction.response.defer()
            safeguard_func = getattr(interaction.client, "check_safeguard", check_safeguard)
            persona_payload = (
                f"Persona name: {name}\nAbout user: {user_p_val}\nCustom instructions: {ai_p_val}"
            )
            sg_result = await evaluate_safeguard(
                safeguard_func, [], persona_payload, "", fail_closed=True
            )
            if is_unsafe_verdict(sg_result):
                policy = sg_result.get("violated_policy", "Safety Policy")
                await interaction.followup.send(
                    f"🛡️ Persona blocked by safeguard ({policy}).",
                    ephemeral=True,
                )
                return

        if self.mode == "create":
            success, msg = await add_new_persona(self.user_id, name, user_p_val, ai_p_val)
            if success:
                await equip_user_persona(self.user_id, name)
                await self.view_obj.refresh_embed(
                    interaction, msg=f"✅ Created & Equipped **{name}**"
                )
            elif interaction.response.is_done():
                await interaction.followup.send(f"❌ Error: {msg}", ephemeral=True)
            else:
                await interaction.response.send_message(f"❌ Error: {msg}", ephemeral=True)
        else:
            await edit_existing_persona(self.user_id, name, user_p_val, ai_p_val)
            await self.view_obj.refresh_embed(interaction, msg=f"✅ Updated **{name}**")


# ───────────────────────────────
# ADVANCED SETTINGS
# ───────────────────────────────

AVAILABLE_TOOLS = [
    ("web_search", "🔍 Web Search", "DuckDuckGo web searching"),
    ("fetch_webpage", "🌐 Fetch Webpage", "Read webpage content and articles"),
    ("execute_code", "🐍 Code Execution", "Run local offline Python scripts"),
    ("generate_media", "🎨 Media Generation", "Generate AI images & TTS speech"),
    ("forum_post", "💬 Forum Post", "Create posts in #urch-bot forum"),
    ("mcp_utilities", "🧰 MCP Utilities", "Calculators, research, packages, news, network"),
    ("mcp_media", "📊 MCP Media", "Charts, Mermaid diagrams, tables, FFmpeg"),
    ("cloud_sandbox", "☁️ Cloud Sandbox", "Guarded Pollinations Linux sandbox (30s)"),
    ("render_ui", "🧩 Interactive UI", "Embeds with buttons, dropdowns, polls & quizzes"),
    ("read_channel", "📜 Channel History", "Read recent, searched, or pinned channel messages"),
]

MODELS_PER_PAGE = 20


def get_model_page_data():
    items = [(k, v) for k, v in MODEL_LIST.items() if is_model_healthy(v)]
    if not items:
        items = list(MODEL_LIST.items())
    chunks = [items[i : i + MODELS_PER_PAGE] for i in range(0, len(items), MODELS_PER_PAGE)]
    return chunks if chunks else [[]]


class ModelSelect(discord.ui.Select):
    def __init__(self, user_id, current_model, page=0):
        chunks = get_model_page_data()
        page = max(0, min(page, len(chunks) - 1))
        current_chunk = chunks[page]

        resolved_current = (
            "Auto"
            if current_model == "Auto"
            else (catalog.resolve_text_key(current_model) or str(current_model))
        )

        options = []
        if page == 0:
            options.append(
                discord.SelectOption(label="🔄 Auto", value="Auto", description="Automatic routing")
            )
        for key, info in current_chunk:
            badges = []
            if info.get("vision"):
                badges.append("Vision")
            if info.get("tools"):
                badges.append("Tools")
            tier_tag = info.get("access_tier", info.get("provider", "")).capitalize()
            meta_parts = []
            if info.get("discordbench_score") is not None:
                meta_parts.append(f"DB {info['discordbench_score']:.1f}")
            if tier_tag:
                meta_parts.append(tier_tag)
            if badges:
                meta_parts.append("/".join(badges))
            meta = " • ".join(meta_parts)
            options.append(
                discord.SelectOption(
                    label=str(info["disp"])[:100],
                    value=key,
                    description=f"{info['id']} ({meta})"[:100],
                )
            )

        for opt in options:
            if opt.value == resolved_current:
                opt.default = True

        super().__init__(
            placeholder="Choose model...", min_values=1, max_values=1, options=options, row=0
        )
        self.user_id = user_id
        self.page = page

    async def callback(self, interaction: discord.Interaction):
        await set_user_ai_param(self.user_id, "model", self.values[0])
        for opt in self.options:
            opt.default = opt.value == self.values[0]
        await self.view.refresh_embed(interaction)


class ReasoningSelect(discord.ui.Select):
    def __init__(self, user_id, current_val):
        options = [
            discord.SelectOption(label="Auto", value="auto", description="Decision-scaled depth"),
            discord.SelectOption(label="None", value="none", description="Fastest responses"),
            discord.SelectOption(label="Low", value="low", description="Light reasoning"),
            discord.SelectOption(label="Medium", value="medium", description="Balanced quality"),
            discord.SelectOption(label="High", value="high", description="Maximum reasoning depth"),
        ]

        for opt in options:
            if opt.value == str(current_val):
                opt.default = True

        super().__init__(
            placeholder="Reasoning Effort", min_values=1, max_values=1, options=options, row=1
        )
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction):
        await set_user_ai_param(self.user_id, "reasoning", self.values[0])
        for opt in self.options:
            opt.default = opt.value == self.values[0]
        await self.view.refresh_embed(interaction)


class ToolingSelect(discord.ui.Select):
    def __init__(self, user_id, current_val):
        if current_val in ("Auto", "True", "all", None, ""):
            enabled_set = {tool_key for tool_key, _, _ in AVAILABLE_TOOLS}
        elif current_val in ("False", "none"):
            enabled_set = set()
        elif isinstance(current_val, list):
            enabled_set = set(current_val)
        else:
            enabled_set = {x.strip() for x in str(current_val).split(",") if x.strip()}

        options = []
        for tool_key, label, desc in AVAILABLE_TOOLS:
            options.append(
                discord.SelectOption(
                    label=label,
                    value=tool_key,
                    description=desc,
                    default=(tool_key in enabled_set),
                )
            )

        super().__init__(
            placeholder="Toggle Tools (Select tools to enable)",
            min_values=0,
            max_values=len(AVAILABLE_TOOLS),
            options=options,
            row=2,
        )
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction):
        selected_tools = self.values
        if not selected_tools:
            tooling_str = "False"
        elif len(selected_tools) == len(AVAILABLE_TOOLS):
            tooling_str = "Auto"
        else:
            tooling_str = ",".join(selected_tools)

        await set_user_ai_param(self.user_id, "tooling", tooling_str)
        for opt in self.options:
            opt.default = opt.value in selected_tools
        await self.view.refresh_embed(interaction)


class TextSettingsView(discord.ui.View):
    def __init__(self, user_id, params, bot, parent_view):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.bot = bot
        self.parent_view = parent_view

        current_model = params.get("model", "Auto")
        resolved_model = (
            "Auto"
            if current_model == "Auto"
            else (catalog.resolve_text_key(current_model) or current_model)
        )
        chunks = get_model_page_data()
        self.model_page = 0
        if resolved_model != "Auto":
            for idx, chunk in enumerate(chunks):
                if any(key == resolved_model for key, _ in chunk):
                    self.model_page = idx
                    break

        self.rebuild_components(params)

    def rebuild_components(self, params):
        self.clear_items()
        chunks = get_model_page_data()
        self.model_page = max(0, min(self.model_page, len(chunks) - 1))

        self.add_item(ModelSelect(self.user_id, params.get("model", "Auto"), page=self.model_page))
        self.add_item(ReasoningSelect(self.user_id, params.get("reasoning", "none")))
        self.add_item(ToolingSelect(self.user_id, params.get("tooling", "Auto")))

        num_btn = discord.ui.Button(
            label="Parameters", style=discord.ButtonStyle.primary, emoji="🔢", row=3
        )
        num_btn.callback = self.numeric_callback
        self.add_item(num_btn)

        if len(chunks) > 1:
            page_btn = discord.ui.Button(
                label=f"Models ({self.model_page + 1}/{len(chunks)})",
                style=discord.ButtonStyle.secondary,
                emoji="🔄",
                row=3,
            )
            page_btn.callback = self.page_callback
            self.add_item(page_btn)

        back_btn = discord.ui.Button(
            label="Back", style=discord.ButtonStyle.secondary, emoji="◀", row=3
        )
        back_btn.callback = self.back_callback
        self.add_item(back_btn)

    async def page_callback(self, interaction: discord.Interaction):
        chunks = get_model_page_data()
        self.model_page = (self.model_page + 1) % len(chunks)
        await self.refresh_embed(interaction)

    def build_embed(self, user_params: dict) -> discord.Embed:
        desc = "## Current Configuration\n"
        model_key = user_params.get("model", "Auto")
        resolved_key = (
            "Auto" if model_key == "Auto" else (catalog.resolve_text_key(model_key) or model_key)
        )
        model_disp = (
            MODEL_LIST.get(resolved_key, {}).get("disp", model_key)
            if resolved_key != "Auto"
            else "Auto"
        )

        tooling_val = user_params.get("tooling", "Auto")
        if tooling_val in ("Auto", "True", "all"):
            tooling_disp = f"All enabled ({len(AVAILABLE_TOOLS)}/{len(AVAILABLE_TOOLS)})"
        elif tooling_val in ("False", "", "none"):
            tooling_disp = "None (Disabled)"
        else:
            enabled = [x.strip() for x in str(tooling_val).split(",") if x.strip()]
            tooling_disp = f"{len(enabled)}/{len(AVAILABLE_TOOLS)} enabled ({', '.join(enabled)})"

        desc += f"**Model:** {model_disp}\n"
        desc += f"**Reasoning:** {user_params.get('reasoning', 'none')}\n"
        desc += f"**Tooling:** {tooling_disp}\n"
        desc += f"**Temperature:** {user_params.get('temperature', 0.7)}\n"
        desc += f"**Max Tokens:** {user_params.get('max_completion_tokens', 16384)}\n"

        return discord.Embed(
            title="💬 Text Settings", description=desc, color=discord.Color.blurple()
        )

    async def refresh_embed(self, interaction: discord.Interaction):
        user_params = await get_user_ai_params(self.user_id)
        self.rebuild_components(user_params)
        embed = self.build_embed(user_params)
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            await interaction.response.edit_message(embed=embed, view=self)

    async def numeric_callback(self, interaction: discord.Interaction):
        params = await get_user_ai_params(self.user_id)
        await interaction.response.send_modal(AdvancedParamsModal(self.user_id, self, params))

    async def back_callback(self, interaction: discord.Interaction):
        await _return_to_hub(interaction, self.user_id, self.bot)


AdvancedSettingsView = TextSettingsView


# ───────────────────────────────
# IMAGE SETTINGS
# ───────────────────────────────


class ImageModelSelect(discord.ui.Select):
    def __init__(self, user_id: str, current_val: str):
        options = [
            discord.SelectOption(
                label="Auto",
                value="Auto",
                description="Let Urch pick automatically",
                default=(not current_val or current_val == "Auto"),
            )
        ]
        healthy = [(k, v) for k, v in catalog.image_models.items() if is_model_healthy(v)]
        if not healthy:
            healthy = list(catalog.image_models.items())
        for key, info in healthy[:24]:
            options.append(
                discord.SelectOption(
                    label=str(info.get("disp", key))[:100],
                    value=key,
                    description=str(info.get("id", key))[:100],
                    default=(current_val == key),
                )
            )
        super().__init__(placeholder="Image Model", options=options, row=0)
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction):
        await set_user_ai_param(self.user_id, "image_model", self.values[0])
        await self.view.refresh_embed(interaction)


class ImageAspectRatioSelect(discord.ui.Select):
    def __init__(self, user_id: str, current_val: str):
        options = [
            discord.SelectOption(
                label="Auto",
                value="Auto",
                description="Model default dimensions",
                default=(not current_val or current_val == "Auto"),
            )
        ]
        for ratio in VALID_NANO_BANANA_ASPECT_RATIOS:
            options.append(
                discord.SelectOption(
                    label=ratio,
                    value=ratio,
                    default=(current_val == ratio),
                )
            )
        super().__init__(placeholder="Aspect Ratio", options=options, row=1)
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction):
        await set_user_ai_param(self.user_id, "image_aspect_ratio", self.values[0])
        await self.view.refresh_embed(interaction)


class ImageSettingsView(discord.ui.View):
    def __init__(self, user_id: str, params: dict, bot, main_view):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.bot = bot
        self.main_view = main_view
        self.rebuild_components(params)

    def rebuild_components(self, params: dict):
        self.clear_items()
        self.add_item(ImageModelSelect(self.user_id, params.get("image_model", "Auto")))
        self.add_item(
            ImageAspectRatioSelect(self.user_id, params.get("image_aspect_ratio", "Auto"))
        )
        back_btn = discord.ui.Button(
            label="Back", style=discord.ButtonStyle.secondary, emoji="◀", row=2
        )
        back_btn.callback = self.back_callback
        self.add_item(back_btn)

    def build_embed(self, user_params: dict) -> discord.Embed:
        desc = (
            f"**Model:** {_format_image_model(user_params.get('image_model', 'Auto'))}\n"
            f"**Aspect Ratio:** {user_params.get('image_aspect_ratio', 'Auto')}"
        )
        return discord.Embed(
            title="🎨 Image Settings", description=desc, color=discord.Color.teal()
        )

    async def refresh_embed(self, interaction: discord.Interaction):
        user_params = await get_user_ai_params(self.user_id)
        self.rebuild_components(user_params)
        embed = self.build_embed(user_params)
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            await interaction.response.edit_message(embed=embed, view=self)

    async def back_callback(self, interaction: discord.Interaction):
        await _return_to_hub(interaction, self.user_id, self.bot)


# ───────────────────────────────
# AUDIO SETTINGS
# ───────────────────────────────


class TTSModelSelect(discord.ui.Select):
    def __init__(self, user_id: str, current_val: str):
        options = [
            discord.SelectOption(
                label="Auto",
                value="Auto",
                description="Default TTS model",
                default=(not current_val or current_val == "Auto"),
            )
        ]
        tts_models = catalog.get_tts_models()
        healthy = [(k, v) for k, v in tts_models.items() if is_model_healthy(v)]
        if not healthy:
            healthy = list(tts_models.items())
        for model_id, info in healthy[:24]:
            options.append(
                discord.SelectOption(
                    label=str(info.get("disp", model_id))[:100],
                    value=model_id,
                    description=model_id[:100],
                    default=(current_val == model_id),
                )
            )
        super().__init__(placeholder="TTS Model", options=options, row=0)
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction):
        await set_user_ai_param(self.user_id, "tts_model", self.values[0])
        await self.view.refresh_embed(interaction)


class TTSVoiceSelect(discord.ui.Select):
    def __init__(self, user_id: str, current_val: str):
        options = [
            discord.SelectOption(
                label="Auto",
                value="Auto",
                description="Default voice (Nova)",
                default=(not current_val or current_val == "Auto"),
            )
        ]
        for label, val in VOICES:
            options.append(
                discord.SelectOption(
                    label=label[:100],
                    value=val,
                    default=(current_val == val),
                )
            )
        super().__init__(placeholder="TTS Voice", options=options, row=1)
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction):
        await set_user_ai_param(self.user_id, "tts_voice", self.values[0])
        await self.view.refresh_embed(interaction)


class STTModelSelect(discord.ui.Select):
    def __init__(self, user_id: str, current_val: str):
        options = [
            discord.SelectOption(
                label="Auto",
                value="Auto",
                description="Default transcription model",
                default=(not current_val or current_val == "Auto"),
            )
        ]
        stt_models = catalog.get_stt_models()
        healthy = [(k, v) for k, v in stt_models.items() if is_model_healthy(v)]
        if not healthy:
            healthy = list(stt_models.items())
        for model_id, info in healthy[:24]:
            options.append(
                discord.SelectOption(
                    label=str(info.get("disp", model_id))[:100],
                    value=model_id,
                    description=model_id[:100],
                    default=(current_val == model_id),
                )
            )
        super().__init__(placeholder="Transcription Model", options=options, row=2)
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction):
        await set_user_ai_param(self.user_id, "stt_model", self.values[0])
        await self.view.refresh_embed(interaction)


class AudioSettingsView(discord.ui.View):
    def __init__(self, user_id: str, params: dict, bot, main_view):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.bot = bot
        self.main_view = main_view
        self.rebuild_components(params)

    def rebuild_components(self, params: dict):
        self.clear_items()
        self.add_item(TTSModelSelect(self.user_id, params.get("tts_model", "Auto")))
        self.add_item(TTSVoiceSelect(self.user_id, params.get("tts_voice", "Auto")))
        self.add_item(STTModelSelect(self.user_id, params.get("stt_model", "Auto")))
        back_btn = discord.ui.Button(
            label="Back", style=discord.ButtonStyle.secondary, emoji="◀", row=3
        )
        back_btn.callback = self.back_callback
        self.add_item(back_btn)

    def build_embed(self, user_params: dict) -> discord.Embed:
        tts_models = catalog.get_tts_models()
        stt_models = catalog.get_stt_models()
        voice_raw = user_params.get("tts_voice", "Auto")
        voice_disp = "Auto" if voice_raw == "Auto" else VOICE_LABELS.get(voice_raw, voice_raw)
        desc = (
            f"**TTS Model:** {_format_audio_model(user_params.get('tts_model', 'Auto'), tts_models)}\n"
            f"**TTS Voice:** {voice_disp}\n"
            f"**Transcription:** {_format_audio_model(user_params.get('stt_model', 'Auto'), stt_models)}"
        )
        return discord.Embed(
            title="🔊 Audio Settings", description=desc, color=discord.Color.purple()
        )

    async def refresh_embed(self, interaction: discord.Interaction):
        user_params = await get_user_ai_params(self.user_id)
        self.rebuild_components(user_params)
        embed = self.build_embed(user_params)
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            await interaction.response.edit_message(embed=embed, view=self)

    async def back_callback(self, interaction: discord.Interaction):
        await _return_to_hub(interaction, self.user_id, self.bot)


def clamp(value, min_value, max_value):
    return max(min_value, min(value, max_value))


class AdvancedParamsModal(discord.ui.Modal, title="Parameters"):
    def __init__(self, user_id, view_obj, params):
        super().__init__()
        self.user_id = user_id
        self.view_obj = view_obj

        # Use passed params
        self.temperature = discord.ui.TextInput(
            label="Temperature (0.0 - 2.0)",
            placeholder="0.7",
            required=False,
            default=str(params.get("temperature", 0.7)),
        )

        self.max_completion_tokens = discord.ui.TextInput(
            label="Max Tokens (5 - 32768)",
            placeholder="16384",
            required=False,
            default=str(params.get("max_completion_tokens", 16384)),
        )

        self.add_item(self.temperature)
        self.add_item(self.max_completion_tokens)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            if self.max_completion_tokens.value:
                raw = int(self.max_completion_tokens.value)
                clamped = clamp(raw, 5, 32768)
                await set_user_ai_param(self.user_id, "max_completion_tokens", clamped)

            if self.temperature.value:
                raw = float(self.temperature.value)
                clamped = clamp(raw, 0.0, 2.0)
                await set_user_ai_param(self.user_id, "temperature", clamped)

            await self.view_obj.refresh_embed(interaction)

        except ValueError:
            await interaction.response.send_message("❌ Invalid number format.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(SettingsCommand(bot))
