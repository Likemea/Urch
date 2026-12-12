# Urch/commands/settings.py
import discord
from discord import app_commands
from discord.ext import commands

from systems.ai.catalog import catalog, is_model_healthy
from systems.ai.quota import compute_quota, format_quota_lines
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

        params_display = []
        for k, v in user_params.items():
            if k in ["user_persona", "ai_persona"] and len(str(v)) > 50:
                val_str = str(v)[:50] + "..."
            elif k == "model":
                if v == "Auto":
                    val_str = "Auto"
                else:
                    resolved = catalog.resolve_text_key(v) or v
                    val_str = MODEL_LIST.get(resolved, {}).get("disp", v)
            elif k == "tooling":
                if v in ("Auto", "True", "all"):
                    val_str = f"All tools enabled ({len(AVAILABLE_TOOLS)}/{len(AVAILABLE_TOOLS)})"
                elif v in ("False", "", "none"):
                    val_str = "None (Disabled)"
                else:
                    enabled = [x.strip() for x in str(v).split(",") if x.strip()]
                    val_str = (
                        f"{len(enabled)}/{len(AVAILABLE_TOOLS)} enabled ({', '.join(enabled)})"
                    )
            else:
                val_str = str(v)

            params_display.append(f"**{k.replace('_', ' ').title()}:** {val_str}")

        params_str = "\n".join(params_display)
        quota_status = await compute_quota.get_status(str(interaction.user.id))
        embed = discord.Embed(
            title="⚙️ Your AI Parameters", description=params_str, color=discord.Color.blue()
        )
        embed.add_field(
            name="Compute Quota",
            value=format_quota_lines(quota_status, show_usd=False),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def edit_settings(self, interaction: discord.Interaction):
        view = MainSettingsView(str(interaction.user.id), self.bot)
        embed = discord.Embed(
            title="⚙️ Settings", description="Choose a category", color=discord.Color.blurple()
        )
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


# ───────────────────────────────
# MAIN SETTINGS VIEW
# ───────────────────────────────


class MainSettingsView(discord.ui.View):
    def __init__(self, user_id, bot):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.bot = bot

    @discord.ui.button(label="Personas", style=discord.ButtonStyle.primary, emoji="🎭")
    async def personas_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        personas, active_name = await get_user_personas(self.user_id)
        view = PersonasView(self.user_id, self.bot, self, personas, active_name)
        await view.refresh_embed(interaction)

    @discord.ui.button(label="Advanced", style=discord.ButtonStyle.secondary, emoji="⚙️")
    async def advanced_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_params = await get_user_ai_params(self.user_id)
        view = AdvancedSettingsView(self.user_id, user_params, self.bot, self)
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
        view = MainSettingsView(self.user_id, self.bot)
        embed = discord.Embed(
            title="⚙️ Settings Menu", description="Choose a category", color=discord.Color.blurple()
        )
        await interaction.response.edit_message(embed=embed, view=view)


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
            meta = f"{tier_tag} • {'/'.join(badges)}" if badges else tier_tag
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


class AdvancedSettingsView(discord.ui.View):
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
            title="🔧 Advanced Settings", description=desc, color=discord.Color.dark_grey()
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
        view = MainSettingsView(self.user_id, self.bot)
        embed = discord.Embed(
            title="⚙️ Settings Menu", description="Choose a category", color=discord.Color.blurple()
        )
        await interaction.response.edit_message(embed=embed, view=view)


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
