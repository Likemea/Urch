# systems/ai/functions/generative_ui.py
"""Declarative Discord Embed + View builder for LLM-generated interactive UIs."""

from __future__ import annotations

import json
import random
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any
from urllib.parse import urlparse

import discord

MAX_PAGES = 10
MAX_COMPONENTS = 25
MAX_FIELDS = 15
MAX_SELECT_OPTIONS = 25
MAX_STATE_KEYS = 20
MAX_MODAL_INPUTS = 5
MAX_MODAL_INPUT_LEN = 200
MAX_ACTIVE_VIEWS = 64
DEFAULT_TIMEOUT = 300
MIN_TIMEOUT = 30
MAX_TIMEOUT = 600

_NO_MENTIONS = discord.AllowedMentions.none()
_VAR_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")
_HEX_COLOR_RE = re.compile(r"^(?:#|0x)?([0-9a-fA-F]{6})$")
_ATTACHMENT_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

NAMED_COLORS: dict[str, int] = {
    "blurple": 0x5865F2,
    "blue": 0x3498DB,
    "green": 0x2ECC71,
    "red": 0xE74C3C,
    "gold": 0xF1C40F,
    "yellow": 0xF1C40F,
    "orange": 0xE67E22,
    "purple": 0x9B59B6,
    "pink": 0xE91E63,
    "teal": 0x1ABC9C,
    "cyan": 0x00BCD4,
    "dark": 0x2B2D31,
    "gray": 0x95A5A6,
    "grey": 0x95A5A6,
    "white": 0xFFFFFF,
}

BUTTON_STYLES: dict[str, discord.ButtonStyle] = {
    "primary": discord.ButtonStyle.primary,
    "blurple": discord.ButtonStyle.primary,
    "blue": discord.ButtonStyle.primary,
    "secondary": discord.ButtonStyle.secondary,
    "gray": discord.ButtonStyle.secondary,
    "grey": discord.ButtonStyle.secondary,
    "success": discord.ButtonStyle.success,
    "green": discord.ButtonStyle.success,
    "danger": discord.ButtonStyle.danger,
    "red": discord.ButtonStyle.danger,
    "link": discord.ButtonStyle.link,
}

VALID_ACTIONS = frozenset(
    {
        "goto",
        "reply",
        "set_state",
        "increment",
        "toggle",
        "vote",
        "quiz",
        "link",
        "modal",
        "ask_urch",
    }
)

# Bounded active view registry prevents unbounded RAM growth on e2-micro.
_ACTIVE_VIEWS: OrderedDict[int, GenerativeUIView] = OrderedDict()

UICallbackHandler = Callable[..., Awaitable[None]]
_UI_CALLBACK_HANDLER: UICallbackHandler | None = None


def register_ui_callback_handler(handler: UICallbackHandler | None) -> None:
    """Register the async callback invoked when an `ask_urch` control is triggered."""
    global _UI_CALLBACK_HANDLER
    _UI_CALLBACK_HANDLER = handler


def _truncate(text: Any, limit: int) -> str:
    s = str(text if text is not None else "").strip()
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 1)].rstrip() + "…"


def _parse_color(raw: Any) -> discord.Color:
    if isinstance(raw, discord.Color):
        return raw
    if isinstance(raw, int) and 0 <= raw <= 0xFFFFFF:
        return discord.Color(raw)
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in NAMED_COLORS:
            return discord.Color(NAMED_COLORS[cleaned])
        match = _HEX_COLOR_RE.match(cleaned)
        if match:
            return discord.Color(int(match.group(1), 16))
    return discord.Color.blurple()


def _safe_http_url(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    url = raw.strip()
    if not url or len(url) > 2048:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return url


def _safe_image_url(raw: Any, allowed_attachments: set[str] | None = None) -> str | None:
    """Allow safe http(s) URLs or attachment://<filename> matching files queued in this turn."""
    http_url = _safe_http_url(raw)
    if http_url:
        return http_url
    if not isinstance(raw, str):
        return None
    url = raw.strip()
    if not url.lower().startswith("attachment://"):
        return None
    fname = url[len("attachment://") :].strip()
    if not fname or ".." in fname or not _ATTACHMENT_NAME_RE.fullmatch(fname):
        return None
    if allowed_attachments is not None:
        if fname in allowed_attachments:
            return f"attachment://{fname}"
        lower_map = {a.lower(): a for a in allowed_attachments}
        matched = lower_map.get(fname.lower())
        if not matched:
            return None
        fname = matched
    return f"attachment://{fname}"


def _render_template(text: Any, state: dict[str, Any]) -> str:
    raw = str(text if text is not None else "")
    if "{" not in raw:
        return raw

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in state:
            return match.group(0)
        val = state[key]
        if isinstance(val, float) and val.is_integer():
            return str(int(val))
        return str(val)

    return _VAR_RE.sub(_replace, raw)


def _normalize_primitive(val: Any) -> str | int | float | bool:
    if isinstance(val, (bool, int, float)):
        return val
    if val is None:
        return ""
    return _truncate(val, 200)


def _normalize_modal_inputs(raw_inputs: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_inputs, list):
        return []
    inputs: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for idx, item in enumerate(raw_inputs[:MAX_MODAL_INPUTS]):
        if not isinstance(item, dict):
            continue
        raw_key = str(item.get("key") or item.get("id") or f"input_{idx + 1}").strip()
        key = re.sub(r"[^a-zA-Z0-9_]+", "_", raw_key).strip("_") or f"input_{idx + 1}"
        if key in seen_keys:
            key = f"{key}_{idx + 1}"
        seen_keys.add(key)

        label = _truncate(item.get("label") or key.replace("_", " ").title(), 45)
        if not label:
            label = f"Input {idx + 1}"

        style_raw = str(item.get("style") or "short").strip().lower()
        style = "paragraph" if style_raw in ("paragraph", "long", "multiline") else "short"

        try:
            max_len = int(item.get("max_length", MAX_MODAL_INPUT_LEN))
        except (TypeError, ValueError):
            max_len = MAX_MODAL_INPUT_LEN
        max_len = max(1, min(MAX_MODAL_INPUT_LEN, max_len))

        inputs.append(
            {
                "key": key,
                "label": label,
                "placeholder": _truncate(item["placeholder"], 100)
                if item.get("placeholder")
                else None,
                "default": _truncate(item["default"], MAX_MODAL_INPUT_LEN)
                if item.get("default") is not None
                else None,
                "style": style,
                "required": bool(item.get("required", True)),
                "max_length": max_len,
            }
        )
    return inputs


def _extract_modal_config(
    raw: dict[str, Any], default_title: str
) -> tuple[str, list[dict[str, Any]]] | None:
    nested = raw.get("modal") if isinstance(raw.get("modal"), dict) else None
    source = nested or raw
    inputs = _normalize_modal_inputs(source.get("inputs") or source.get("fields"))
    if not inputs:
        return None
    title = _truncate(
        source.get("modal_title") or source.get("title") or raw.get("modal_title") or default_title,
        45,
    )
    return (title or "Input", inputs)


def _normalize_component(raw: Any, idx: int) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None

    comp_type = str(raw.get("type") or "button").strip().lower()
    row = raw.get("row")
    if row is not None:
        try:
            row = max(0, min(4, int(row)))
        except (TypeError, ValueError):
            row = None

    if comp_type == "select":
        raw_opts = raw.get("options")
        if not isinstance(raw_opts, list) or not raw_opts:
            return None
        options: list[dict[str, Any]] = []
        seen_values: set[str] = set()
        for opt_idx, opt in enumerate(raw_opts[:MAX_SELECT_OPTIONS]):
            if not isinstance(opt, dict):
                continue
            label = _truncate(opt.get("label") or opt.get("value") or f"Option {opt_idx + 1}", 100)
            if not label:
                continue
            value = _truncate(opt.get("value") or f"opt_{opt_idx}", 100)
            if value in seen_values:
                value = _truncate(f"{value}_{opt_idx}", 100)
            seen_values.add(value)
            entry: dict[str, Any] = {
                "label": label,
                "value": value,
                "description": _truncate(opt["description"], 100)
                if opt.get("description")
                else None,
                "emoji": _truncate(opt["emoji"], 32) if opt.get("emoji") else None,
            }
            for k in (
                "action",
                "target",
                "goto",
                "text",
                "reply",
                "ephemeral",
                "updates",
                "set_state",
                "key",
                "delta",
                "min",
                "max",
                "on_value",
                "off_value",
                "correct",
                "feedback",
                "points",
                "next_page",
                "prompt",
                "include_state",
                "in_place",
            ):
                if k in opt:
                    entry[k] = opt[k]
            modal_cfg = _extract_modal_config(opt, label)
            if modal_cfg:
                entry["modal_title"], entry["inputs"] = modal_cfg
                if not entry.get("action"):
                    entry["action"] = "modal"
            options.append(entry)
        if not options:
            return None
        return {
            "type": "select",
            "placeholder": _truncate(raw.get("placeholder") or "Choose an option...", 100),
            "disabled": bool(raw.get("disabled", False)),
            "row": row,
            "options": options,
        }

    # Default: button
    action = str(raw.get("action") or "").strip().lower()
    if not action:
        if raw.get("url"):
            action = "link"
        elif raw.get("inputs") is not None or isinstance(raw.get("modal"), dict):
            action = "modal"
        elif raw.get("prompt") is not None:
            action = "ask_urch"
        elif raw.get("target") is not None or raw.get("goto") is not None:
            action = "goto"
        elif raw.get("correct") is not None:
            action = "quiz"
        elif raw.get("option") is not None:
            action = "vote"
        elif raw.get("updates") is not None:
            action = "set_state"
        elif raw.get("delta") is not None:
            action = "increment"
        elif raw.get("on_value") is not None or raw.get("off_value") is not None:
            action = "toggle"
        else:
            action = "reply"

    if action not in VALID_ACTIONS:
        action = "reply"

    url = _safe_http_url(raw.get("url")) if action == "link" else None
    if action == "link" and not url:
        return None

    label = _truncate(raw.get("label") or f"Button {idx + 1}", 80)
    emoji = _truncate(raw["emoji"], 32) if raw.get("emoji") else None
    if not label and not emoji:
        label = f"Button {idx + 1}"

    modal_cfg = _extract_modal_config(raw, label) if action == "modal" else None
    if action == "modal" and not modal_cfg:
        return None

    style_key = "link" if action == "link" else str(raw.get("style") or "secondary").strip().lower()
    if style_key == "link" and action != "link":
        style_key = "secondary"

    comp: dict[str, Any] = {
        "type": "button",
        "label": label,
        "emoji": emoji,
        "style": style_key if style_key in BUTTON_STYLES else "secondary",
        "disabled": bool(raw.get("disabled", False)),
        "row": row,
        "action": action,
        "url": url,
    }
    for k in (
        "target",
        "goto",
        "text",
        "reply",
        "ephemeral",
        "updates",
        "key",
        "delta",
        "min",
        "max",
        "on_value",
        "off_value",
        "on_label",
        "off_label",
        "option",
        "allow_multiple",
        "correct",
        "feedback",
        "points",
        "next_page",
        "prompt",
        "include_state",
        "in_place",
    ):
        if k in raw:
            comp[k] = raw[k]
    if action == "vote" and not comp.get("option"):
        comp["option"] = label
    if modal_cfg:
        comp["modal_title"], comp["inputs"] = modal_cfg
    return comp


def _normalize_page(
    raw: Any, idx: int, *, allowed_attachments: set[str] | None = None
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raw = {}
    page_id = _truncate(raw.get("id") or f"page_{idx}", 64) or f"page_{idx}"
    fields: list[dict[str, Any]] = []
    raw_fields = raw.get("fields")
    if isinstance(raw_fields, list):
        for f in raw_fields[:MAX_FIELDS]:
            if not isinstance(f, dict):
                continue
            name = _truncate(f.get("name"), 256)
            value = _truncate(f.get("value"), 1024)
            if name and value:
                fields.append(
                    {"name": name, "value": value, "inline": bool(f.get("inline", False))}
                )

    page_components: list[dict[str, Any]] = []
    if isinstance(raw.get("components"), list):
        for c_idx, c in enumerate(raw["components"][:MAX_COMPONENTS]):
            norm = _normalize_component(c, c_idx)
            if norm:
                page_components.append(norm)

    return {
        "id": page_id,
        "title": _truncate(raw.get("title"), 256) if raw.get("title") else "",
        "description": _truncate(raw.get("description"), 4000) if raw.get("description") else "",
        "color": raw.get("color"),
        "footer": _truncate(raw.get("footer"), 2048) if raw.get("footer") else "",
        "thumbnail": _safe_image_url(raw.get("thumbnail"), allowed_attachments),
        "image": _safe_image_url(raw.get("image"), allowed_attachments),
        "fields": fields,
        "components": page_components,
    }


def normalize_ui_spec(
    spec: dict[str, Any], *, allowed_attachments: set[str] | None = None
) -> dict[str, Any]:
    """Validate and normalize an LLM-provided UI spec into a safe internal structure."""
    if not isinstance(spec, dict):
        raise ValueError("UI spec must be a JSON object.")

    raw_pages = spec.get("pages")
    pages: list[dict[str, Any]] = []
    if isinstance(raw_pages, list) and raw_pages:
        for idx, p in enumerate(raw_pages[:MAX_PAGES]):
            pages.append(_normalize_page(p, idx, allowed_attachments=allowed_attachments))
    else:
        raw_embed = spec.get("embed")
        if isinstance(raw_embed, dict):
            pages.append(_normalize_page(raw_embed, 0, allowed_attachments=allowed_attachments))
        else:
            # Forgiving fallback when top-level title/description/fields are passed directly.
            pages.append(_normalize_page(spec, 0, allowed_attachments=allowed_attachments))

    shared_components: list[dict[str, Any]] = []
    if isinstance(spec.get("components"), list):
        for idx, c in enumerate(spec["components"][:MAX_COMPONENTS]):
            norm = _normalize_component(c, idx)
            if norm:
                shared_components.append(norm)

    has_embed_content = any(
        p["title"] or p["description"] or p["fields"] or p["image"] or p["thumbnail"] for p in pages
    )
    has_components = bool(shared_components) or any(p["components"] for p in pages)
    if not has_embed_content and not has_components:
        raise ValueError(
            "UI spec needs at least an embed (title/description/fields) or one valid component."
        )

    raw_state = spec.get("state")
    state: dict[str, str | int | float | bool] = {}
    if isinstance(raw_state, dict):
        for k, v in list(raw_state.items())[:MAX_STATE_KEYS]:
            key = str(k).strip()
            if key and re.fullmatch(r"[a-zA-Z0-9_]+", key):
                state[key] = _normalize_primitive(v)

    has_vote = any(
        c.get("action") == "vote"
        for c in shared_components + [comp for p in pages for comp in p["components"]]
    )
    if "public" in spec and spec["public"] is not None:
        public = bool(spec["public"])
    else:
        public = has_vote

    try:
        timeout = int(spec.get("timeout", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    timeout = max(MIN_TIMEOUT, min(MAX_TIMEOUT, timeout))

    return {
        "pages": pages,
        "components": shared_components,
        "state": state,
        "public": public,
        "timeout": timeout,
        "has_vote": has_vote,
    }


def _pack_rows(components: list[dict[str, Any]]) -> list[tuple[dict[str, Any], int]]:
    """Assign valid Discord rows (0..4), respecting 5 buttons or 1 select per row."""
    row_widths = [0, 0, 0, 0, 0]
    packed: list[tuple[dict[str, Any], int]] = []

    for comp in components[:MAX_COMPONENTS]:
        width = 5 if comp["type"] == "select" else 1
        preferred = comp.get("row")
        chosen_row: int | None = None

        if isinstance(preferred, int) and 0 <= preferred <= 4:
            if row_widths[preferred] + width <= 5:
                chosen_row = preferred

        if chosen_row is None:
            for r in range(5):
                if row_widths[r] + width <= 5:
                    chosen_row = r
                    break

        if chosen_row is None:
            break

        row_widths[chosen_row] += width
        packed.append((comp, chosen_row))

    return packed


def _render_poll_bar(count: int, total: int, width: int = 10) -> str:
    pct = int(round((count / total) * 100)) if total > 0 else 0
    filled = int(round((count / total) * width)) if total > 0 else 0
    return f"`{'█' * filled}{'░' * (width - filled)}` {pct}% ({count})"


def _safe_num(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _register_view(view: GenerativeUIView) -> None:
    vid = id(view)
    _ACTIVE_VIEWS[vid] = view
    _ACTIVE_VIEWS.move_to_end(vid)
    while len(_ACTIVE_VIEWS) > MAX_ACTIVE_VIEWS:
        _, oldest = _ACTIVE_VIEWS.popitem(last=False)
        oldest.stop()


def _unregister_view(view: GenerativeUIView) -> None:
    _ACTIVE_VIEWS.pop(id(view), None)


class _GenButton(discord.ui.Button):
    def __init__(self, ui_view: GenerativeUIView, comp: dict[str, Any], row: int):
        self.ui_view = ui_view
        self.comp = comp

        label = ui_view.resolve_button_label(comp)
        style = BUTTON_STYLES.get(comp["style"], discord.ButtonStyle.secondary)
        kwargs: dict[str, Any] = {
            "label": _truncate(label, 80) if label else None,
            "style": style,
            "disabled": bool(comp.get("disabled", False)),
            "row": row,
        }
        if comp.get("emoji"):
            kwargs["emoji"] = comp["emoji"]
        if comp["action"] == "link":
            kwargs["url"] = comp["url"]
            kwargs["style"] = discord.ButtonStyle.link
        super().__init__(**kwargs)

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.ui_view.handle_action(interaction, self.comp)


class _GenSelect(discord.ui.Select):
    def __init__(self, ui_view: GenerativeUIView, comp: dict[str, Any], row: int):
        self.ui_view = ui_view
        self.comp = comp
        self.option_map: dict[str, dict[str, Any]] = {}

        discord_options: list[discord.SelectOption] = []
        for opt in comp["options"]:
            self.option_map[opt["value"]] = opt
            opt_kwargs: dict[str, Any] = {
                "label": _truncate(ui_view.render_text(opt["label"]), 100) or opt["value"],
                "value": opt["value"],
            }
            if opt.get("description"):
                opt_kwargs["description"] = _truncate(ui_view.render_text(opt["description"]), 100)
            if opt.get("emoji"):
                opt_kwargs["emoji"] = opt["emoji"]
            discord_options.append(discord.SelectOption(**opt_kwargs))

        super().__init__(
            placeholder=_truncate(ui_view.render_text(comp["placeholder"]), 100),
            min_values=1,
            max_values=1,
            options=discord_options,
            disabled=bool(comp.get("disabled", False)),
            row=row,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        selected = self.values[0] if self.values else None
        opt = self.option_map.get(selected) if selected is not None else None
        if not opt:
            await interaction.response.defer()
            return
        await self.ui_view.handle_action(interaction, opt)


class _GenModal(discord.ui.Modal):
    """Ephemeral Discord form dialog that writes 1-5 text inputs into view state."""

    def __init__(self, ui_view: GenerativeUIView, cfg: dict[str, Any]):
        title = _truncate(ui_view.render_text(cfg.get("modal_title") or "Input"), 45) or "Input"
        super().__init__(title=title, timeout=min(ui_view.timeout or DEFAULT_TIMEOUT, 300))
        self.ui_view = ui_view
        self.cfg = cfg
        self.field_inputs: list[tuple[str, discord.ui.TextInput]] = []

        for field in cfg.get("inputs", [])[:MAX_MODAL_INPUTS]:
            style = (
                discord.TextStyle.paragraph
                if field.get("style") == "paragraph"
                else discord.TextStyle.short
            )
            kwargs: dict[str, Any] = {
                "label": _truncate(ui_view.render_text(field["label"]), 45) or field["key"],
                "style": style,
                "required": bool(field.get("required", True)),
                "max_length": int(field.get("max_length", MAX_MODAL_INPUT_LEN)),
            }
            if field.get("placeholder"):
                kwargs["placeholder"] = _truncate(ui_view.render_text(field["placeholder"]), 100)
            if field.get("default") is not None:
                kwargs["default"] = _truncate(
                    ui_view.render_text(field["default"]), MAX_MODAL_INPUT_LEN
                )
            text_input = discord.ui.TextInput(**kwargs)
            self.field_inputs.append((field["key"], text_input))
            self.add_item(text_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        values = {key: ti.value for key, ti in self.field_inputs}
        await self.ui_view._handle_modal_submit(interaction, self.cfg, values)


class GenerativeUIView(discord.ui.View):
    """Stateful declarative View backing an LLM-generated Discord embed and controls."""

    def __init__(
        self,
        spec: dict[str, Any],
        *,
        owner_id: str | None = None,
        callback_handler: UICallbackHandler | None = None,
        allowed_attachments: set[str] | None = None,
    ):
        self.spec = normalize_ui_spec(spec, allowed_attachments=allowed_attachments)
        super().__init__(timeout=self.spec["timeout"])
        self.owner_id = str(owner_id) if owner_id is not None else None
        self.public: bool = self.spec["public"]
        self.pages: list[dict[str, Any]] = self.spec["pages"]
        self.shared_components: list[dict[str, Any]] = self.spec["components"]
        self.state: dict[str, Any] = dict(self.spec["state"])
        self.current_page_idx: int = 0
        self.votes: dict[str, set[str]] = {}
        self.answered_pages: set[str] = set()
        self.message: discord.Message | None = None
        self._busy: bool = False
        self._callback_handler = callback_handler

        self._init_vote_buckets()
        self._normalize_quiz_pages()
        self.rebuild_components()
        _register_view(self)

    def summarize_for_history(self) -> str:
        """Compact summary of the current screen and state for conversation history."""
        page = self.current_page
        ctx = self._template_context()
        title = _truncate(_render_template(page["title"], ctx), 80) if page["title"] else "UI"
        parts = [f"title={title!r}"]
        if self.state:
            state_str = _truncate(json.dumps(self.state, ensure_ascii=False), 200)
            parts.append(f"state={state_str}")
        if self.votes:
            tally = {opt: len(voters) for opt, voters in self.votes.items()}
            parts.append(f"votes={_truncate(json.dumps(tally, ensure_ascii=False), 120)}")
        return f"[Interactive UI: {', '.join(parts)}]"

    def _set_controls_disabled(self, disabled: bool) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button) and child.style == discord.ButtonStyle.link:
                continue
            if hasattr(child, "disabled"):
                child.disabled = disabled

    def _init_vote_buckets(self) -> None:
        for comp in self._all_components():
            if comp.get("action") == "vote":
                opt = str(comp.get("option") or comp.get("label") or "")
                if opt:
                    self.votes.setdefault(opt, set())

    def _normalize_quiz_pages(self) -> None:
        """Prevent LLMs from telegraphing quiz answers via button color or always-first order."""
        for page in self.pages:
            quiz_indices = [
                i
                for i, c in enumerate(page["components"])
                if c.get("type") == "button" and c.get("action") == "quiz"
            ]
            if len(quiz_indices) < 2:
                continue
            quiz_buttons = [page["components"][i] for i in quiz_indices]
            styles = {b.get("style") for b in quiz_buttons}
            if len(styles) > 1 or styles <= {"success", "danger"}:
                for b in quiz_buttons:
                    b["style"] = "secondary"
            random.shuffle(quiz_buttons)
            for idx, btn in zip(quiz_indices, quiz_buttons, strict=True):
                page["components"][idx] = btn

    def _all_components(self) -> list[dict[str, Any]]:
        items = list(self.shared_components)
        for p in self.pages:
            items.extend(p["components"])
        return items

    @property
    def current_page(self) -> dict[str, Any]:
        self.current_page_idx = max(0, min(self.current_page_idx, len(self.pages) - 1))
        return self.pages[self.current_page_idx]

    def _template_context(self) -> dict[str, Any]:
        ctx: dict[str, Any] = dict(self.state)
        ctx["page"] = self.current_page_idx + 1
        ctx["total_pages"] = len(self.pages)
        total_votes = sum(len(v) for v in self.votes.values())
        ctx["total_votes"] = total_votes
        if self.votes:
            lines = [
                f"**{opt}** — {_render_poll_bar(len(voters), total_votes)}"
                for opt, voters in self.votes.items()
            ]
            ctx["poll_results"] = "\n".join(lines)
            for opt, voters in self.votes.items():
                slug = re.sub(r"[^a-zA-Z0-9_]+", "_", opt.lower()).strip("_")
                if slug:
                    ctx[f"vote_{slug}"] = len(voters)
        return ctx

    def render_text(self, text: Any) -> str:
        return _render_template(text, self._template_context())

    def resolve_button_label(self, comp: dict[str, Any]) -> str:
        if comp.get("action") == "toggle" and comp.get("key"):
            key = str(comp["key"])
            on_val = comp.get("on_value", True)
            is_on = self.state.get(key) == on_val
            if is_on and comp.get("on_label"):
                return self.render_text(comp["on_label"])
            if not is_on and comp.get("off_label"):
                return self.render_text(comp["off_label"])
        return self.render_text(comp.get("label", ""))

    def build_embed(self) -> discord.Embed:
        page = self.current_page
        ctx = self._template_context()

        title = _truncate(_render_template(page["title"], ctx), 256) if page["title"] else None
        desc = (
            _truncate(_render_template(page["description"], ctx), 4000)
            if page["description"]
            else None
        )
        embed = discord.Embed(
            title=title or None,
            description=desc or None,
            color=_parse_color(page["color"]),
        )
        for field in page["fields"]:
            fname = _truncate(_render_template(field["name"], ctx), 256)
            fval = _truncate(_render_template(field["value"], ctx), 1024)
            if fname and fval:
                embed.add_field(name=fname, value=fval, inline=field["inline"])

        # Auto-append live poll results when vote buttons exist and template didn't inline them.
        if self.votes and "{poll_results}" not in (page["description"] or ""):
            already_in_fields = any("{poll_results}" in f["value"] for f in page["fields"])
            if not already_in_fields and len(embed.fields) < MAX_FIELDS:
                embed.add_field(
                    name=f"Votes ({ctx['total_votes']})",
                    value=_truncate(ctx["poll_results"], 1024),
                    inline=False,
                )

        if page["thumbnail"]:
            embed.set_thumbnail(url=page["thumbnail"])
        if page["image"]:
            embed.set_image(url=page["image"])

        if page["footer"]:
            embed.set_footer(text=_truncate(_render_template(page["footer"], ctx), 2048))
        elif len(self.pages) > 1:
            embed.set_footer(text=f"Page {self.current_page_idx + 1}/{len(self.pages)}")

        return embed

    def rebuild_components(self) -> None:
        self.clear_items()
        active_comps = list(self.current_page["components"]) + list(self.shared_components)
        for comp, row in _pack_rows(active_comps):
            try:
                if comp["type"] == "select":
                    self.add_item(_GenSelect(self, comp, row))
                else:
                    self.add_item(_GenButton(self, comp, row))
            except Exception:
                # Skip invalid emoji/component definitions rather than failing the whole view.
                continue

    def _resolve_target_page(self, target: Any) -> int | None:
        if target is None or not self.pages:
            return None
        if isinstance(target, int):
            return max(0, min(len(self.pages) - 1, target))
        s = str(target).strip()
        if s.lower() == "next":
            return (self.current_page_idx + 1) % len(self.pages)
        if s.lower() == "prev":
            return (self.current_page_idx - 1) % len(self.pages)
        for idx, p in enumerate(self.pages):
            if p["id"] == s:
                return idx
        try:
            idx_num = int(s)
            return max(0, min(len(self.pages) - 1, idx_num))
        except ValueError:
            return None

    async def _check_access(
        self, interaction: discord.Interaction, *, is_vote: bool = False
    ) -> bool:
        if self.public or is_vote or self.owner_id is None:
            return True
        if str(interaction.user.id) == self.owner_id:
            return True
        await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        return False

    async def handle_action(self, interaction: discord.Interaction, cfg: dict[str, Any]) -> None:
        action = str(cfg.get("action") or "").strip().lower()
        if not action:
            if cfg.get("inputs"):
                action = "modal"
            elif cfg.get("prompt") is not None:
                action = "ask_urch"
            elif cfg.get("goto") is not None or cfg.get("target") is not None:
                action = "goto"
            elif cfg.get("correct") is not None:
                action = "quiz"
            elif cfg.get("updates") is not None or cfg.get("set_state") is not None:
                action = "set_state"
            elif cfg.get("delta") is not None:
                action = "increment"
            elif cfg.get("on_value") is not None or cfg.get("off_value") is not None:
                action = "toggle"
            else:
                action = "reply"

        if action == "modal":
            await self._handle_modal(interaction, cfg)
            return

        if action == "ask_urch":
            await self._handle_ask_urch(interaction, cfg)
            return

        if not await self._check_access(interaction, is_vote=(action == "vote")):
            return

        mutated = False
        reply_text: str | None = None
        reply_ephemeral = bool(cfg.get("ephemeral", True))

        if action == "goto":
            target = cfg.get("target") if cfg.get("target") is not None else cfg.get("goto")
            idx = self._resolve_target_page(target)
            if idx is not None and idx != self.current_page_idx:
                self.current_page_idx = idx
                mutated = True

        elif action == "reply":
            raw_text = cfg.get("text") if cfg.get("text") is not None else cfg.get("reply")
            reply_text = self.render_text(raw_text or "Done.")

        elif action == "set_state":
            updates = cfg.get("updates") or cfg.get("set_state")
            if isinstance(updates, dict):
                for k, v in updates.items():
                    key = str(k).strip()
                    if (
                        key
                        and re.fullmatch(r"[a-zA-Z0-9_]+", key)
                        and (key in self.state or len(self.state) < MAX_STATE_KEYS)
                    ):
                        self.state[key] = _normalize_primitive(v)
                        mutated = True

        elif action == "increment":
            key = str(cfg.get("key") or "count").strip()
            if (
                key
                and re.fullmatch(r"[a-zA-Z0-9_]+", key)
                and (key in self.state or len(self.state) < MAX_STATE_KEYS)
            ):
                cur = _safe_num(self.state.get(key, 0), 0.0)
                delta = _safe_num(cfg.get("delta", 1), 1.0)
                nxt = cur + delta
                if cfg.get("min") is not None:
                    nxt = max(_safe_num(cfg["min"], nxt), nxt)
                if cfg.get("max") is not None:
                    nxt = min(_safe_num(cfg["max"], nxt), nxt)
                self.state[key] = int(nxt) if float(nxt).is_integer() else round(nxt, 4)
                mutated = True

        elif action == "toggle":
            key = str(cfg.get("key") or "toggled").strip()
            if (
                key
                and re.fullmatch(r"[a-zA-Z0-9_]+", key)
                and (key in self.state or len(self.state) < MAX_STATE_KEYS)
            ):
                on_val = _normalize_primitive(cfg.get("on_value", True))
                off_val = _normalize_primitive(cfg.get("off_value", False))
                self.state[key] = off_val if self.state.get(key) == on_val else on_val
                mutated = True

        elif action == "vote":
            opt = str(cfg.get("option") or cfg.get("label") or "").strip()
            uid = str(interaction.user.id)
            allow_multiple = bool(cfg.get("allow_multiple", False))
            if opt:
                bucket = self.votes.setdefault(opt, set())
                if uid in bucket:
                    bucket.remove(uid)
                else:
                    if not allow_multiple:
                        for other_opt, voters in self.votes.items():
                            if other_opt != opt:
                                voters.discard(uid)
                    bucket.add(uid)
                mutated = True

        elif action == "quiz":
            is_correct = bool(cfg.get("correct", False))
            page_id = self.current_page["id"]
            already_answered = page_id in self.answered_pages
            points = int(_safe_num(cfg.get("points", 1), 1))
            if not already_answered:
                self.answered_pages.add(page_id)
                self.state["answered"] = len(self.answered_pages)
                if is_correct:
                    cur_score = int(_safe_num(self.state.get("score", 0), 0))
                    self.state["score"] = cur_score + points
                self.state["last_result"] = "Correct" if is_correct else "Wrong"
                mutated = True
            feedback = self.render_text(
                cfg.get("feedback") or ("Correct!" if is_correct else "Not quite.")
            )
            prefix = "✅ " if is_correct else "❌ "
            if already_answered:
                reply_text = f"{prefix}{feedback} *(already scored)*"
            else:
                reply_text = f"{prefix}{feedback}"
            if cfg.get("next_page") is not None:
                nxt_idx = self._resolve_target_page(cfg["next_page"])
                if nxt_idx is not None and nxt_idx != self.current_page_idx:
                    self.current_page_idx = nxt_idx
                    mutated = True

        # Optional chained navigation or reply for state-mutating actions.
        if action in ("set_state", "increment", "toggle"):
            if cfg.get("goto") is not None:
                nxt_idx = self._resolve_target_page(cfg["goto"])
                if nxt_idx is not None and nxt_idx != self.current_page_idx:
                    self.current_page_idx = nxt_idx
                    mutated = True
            if cfg.get("reply") is not None and reply_text is None:
                reply_text = self.render_text(cfg["reply"])

        if mutated:
            self.rebuild_components()
            embed = self.build_embed()
            await interaction.response.edit_message(embed=embed, view=self)
            if reply_text:
                with suppress(Exception):
                    await interaction.followup.send(
                        _truncate(reply_text, 1900),
                        ephemeral=reply_ephemeral,
                        allowed_mentions=_NO_MENTIONS,
                    )
        elif reply_text:
            await interaction.response.send_message(
                _truncate(reply_text, 1900),
                ephemeral=reply_ephemeral,
                allowed_mentions=_NO_MENTIONS,
            )
        else:
            await interaction.response.defer()

    async def _handle_modal(self, interaction: discord.Interaction, cfg: dict[str, Any]) -> None:
        if cfg.get("prompt") is not None:
            if self.owner_id is not None and str(interaction.user.id) != self.owner_id:
                await interaction.response.send_message("This isn't your menu.", ephemeral=True)
                return
            if self._busy:
                await interaction.response.send_message(
                    "Already processing an action.", ephemeral=True
                )
                return
        elif not await self._check_access(interaction):
            return

        if not cfg.get("inputs"):
            await interaction.response.defer()
            return

        modal = _GenModal(self, cfg)
        await interaction.response.send_modal(modal)

    async def _handle_modal_submit(
        self,
        interaction: discord.Interaction,
        cfg: dict[str, Any],
        values: dict[str, str],
    ) -> None:
        for raw_key, raw_val in values.items():
            key = str(raw_key).strip()
            if (
                key
                and re.fullmatch(r"[a-zA-Z0-9_]+", key)
                and (key in self.state or len(self.state) < MAX_STATE_KEYS)
            ):
                self.state[key] = _normalize_primitive(raw_val)

        target = cfg.get("goto") if cfg.get("goto") is not None else cfg.get("target")
        if target is not None:
            nxt_idx = self._resolve_target_page(target)
            if nxt_idx is not None:
                self.current_page_idx = nxt_idx

        if cfg.get("prompt") is not None:
            await self._handle_ask_urch(interaction, cfg, update_embed=True)
            return

        self.rebuild_components()
        embed = self.build_embed()
        try:
            await interaction.response.edit_message(embed=embed, view=self)
        except Exception:
            with suppress(Exception):
                await interaction.response.defer()
            target_msg = self.message or interaction.message
            if target_msg is not None:
                with suppress(Exception):
                    await target_msg.edit(embed=embed, view=self)

        raw_reply = cfg.get("reply") if cfg.get("reply") is not None else cfg.get("text")
        if raw_reply is not None:
            reply_text = self.render_text(raw_reply)
            reply_ephemeral = bool(cfg.get("ephemeral", True))
            with suppress(Exception):
                await interaction.followup.send(
                    _truncate(reply_text, 1900),
                    ephemeral=reply_ephemeral,
                    allowed_mentions=_NO_MENTIONS,
                )

    async def _handle_ask_urch(
        self,
        interaction: discord.Interaction,
        cfg: dict[str, Any],
        *,
        update_embed: bool = False,
    ) -> None:
        # Urch callbacks are strictly owner-only even on public views to prevent quota abuse.
        if self.owner_id is not None and str(interaction.user.id) != self.owner_id:
            await interaction.response.send_message("This isn't your menu.", ephemeral=True)
            return

        if self._busy:
            await interaction.response.send_message("Already processing an action.", ephemeral=True)
            return

        handler = self._callback_handler or _UI_CALLBACK_HANDLER
        if handler is None:
            await interaction.response.send_message(
                "UI callbacks aren't available right now.", ephemeral=True
            )
            return

        raw_prompt = cfg.get("prompt") or cfg.get("label") or "Continue"
        prompt_text = _truncate(self.render_text(raw_prompt), 1200)
        if bool(cfg.get("include_state", True)):
            snapshot: dict[str, Any] = dict(self.state)
            if self.votes:
                snapshot["votes"] = {opt: len(voters) for opt, voters in self.votes.items()}
            if snapshot:
                state_json = _truncate(json.dumps(snapshot, ensure_ascii=False), 400)
                prompt_text = f"{prompt_text}\n[UI state: {state_json}]"

        self._busy = True
        self._set_controls_disabled(True)
        edit_kwargs: dict[str, Any] = {"view": self}
        if update_embed:
            edit_kwargs["embed"] = self.build_embed()
        try:
            await interaction.response.edit_message(**edit_kwargs)
        except Exception:
            with suppress(Exception):
                await interaction.response.defer()
            if update_embed:
                target_msg = self.message or interaction.message
                if target_msg is not None:
                    with suppress(Exception):
                        await target_msg.edit(**edit_kwargs)

        try:
            await handler(
                interaction=interaction,
                view=self,
                prompt=prompt_text,
                in_place=bool(cfg.get("in_place", True)),
            )
        finally:
            self._busy = False
            if not self.is_finished():
                self.rebuild_components()
                target_msg = self.message or interaction.message
                if target_msg is not None:
                    with suppress(Exception):
                        await target_msg.edit(view=self)

    async def on_timeout(self) -> None:
        _unregister_view(self)
        self._set_controls_disabled(True)
        if self.message is not None:
            with suppress(Exception):
                await self.message.edit(view=self)


def build_generative_ui(
    spec: dict[str, Any],
    *,
    owner_id: str | None = None,
    callback_handler: UICallbackHandler | None = None,
    allowed_attachments: set[str] | None = None,
) -> tuple[discord.Embed, GenerativeUIView]:
    """Validate spec and construct the initial (Embed, GenerativeUIView) pair."""
    view = GenerativeUIView(
        spec,
        owner_id=owner_id,
        callback_handler=callback_handler,
        allowed_attachments=allowed_attachments,
    )
    embed = view.build_embed()
    return embed, view
