# Urch/agent.py

import asyncio
import json
import re
import time
import uuid
from contextlib import suppress
from urllib.parse import urlparse

import discord

from systems.ai.functions.dispatcher import dispatch_tool_call
from systems.ai.functions.tools_schema import AGENT_TOOLS
from systems.ai.prompts import resolve_enabled_tool_names, wrap_untrusted_tool_output
from systems.ai.providers import (
    DEFAULT_MAX_COMPLETION_TOKENS,
    DEFAULT_PROVIDER_TIMEOUT,
    FALLBACK_MODEL_KEY,
    MODELS,
    call_provider,
    current_request_timeout,
)
from systems.ai.usage import current_usage_user_id

MAX_STEPS = 15
MAX_LOOP_SECONDS = 180.0
MAX_LIVE_STATUS_LINES = 5
LENGTH_TRUNCATION_NOTICE = "\n\n*(Response cut off — token limit reached)*"

# Reading untrusted external content taints the turn and blocks public forum posting.
TAINT_SOURCE_TOOLS = frozenset({"web_search", "fetch_webpage", "mcp_utilities", "read_channel"})
TAINT_BLOCKED_TOOLS = frozenset({"forum_post"})
READ_ONLY_TOOLS = frozenset(
    {"web_search", "fetch_webpage", "mcp_utilities", "load_skill", "read_channel"}
)
UNTRUSTED_OUTPUT_TOOLS = frozenset(
    {
        "web_search",
        "fetch_webpage",
        "mcp_utilities",
        "execute_code",
        "cloud_sandbox",
        "read_channel",
    }
)

_TOOL_META: dict[str, tuple[str, str]] = {
    "web_search": ("🔎", "Search"),
    "fetch_webpage": ("🌐", "Web Fetch"),
    "execute_code": ("🐍", "Python"),
    "generate_media": ("🎨", "Media"),
    "generate_image": ("🎨", "Media"),
    "generate_audio": ("🔊", "Audio"),
    "forum_post": ("📌", "Forum Post"),
    "mcp_utilities": ("🧰", "MCP Utility"),
    "mcp_media": ("📊", "MCP Media"),
    "cloud_sandbox": ("☁️", "Cloud Sandbox"),
    "render_ui": ("🧩", "Interactive UI"),
    "read_channel": ("📜", "Channel History"),
    "load_skill": ("📖", "Skill"),
}

_SUMMARY_CTRL_RE = re.compile(r"[\x00-\x1f\x7f`]+")
_NO_MENTIONS = discord.AllowedMentions.none()
_UNSET = object()


class _AgentStoppedError(Exception):
    """Internal signal raised when the user cancels an active agent loop."""


class AgentStopView(discord.ui.View):
    """Stop button attached to the live status message while tools are running."""

    def __init__(self, owner_id: str | None, cancel_event: asyncio.Event):
        super().__init__(timeout=MAX_LOOP_SECONDS + 30.0)
        self.owner_id = str(owner_id) if owner_id is not None else None
        self.cancel_event = cancel_event

    def _is_authorized(self, interaction: discord.Interaction) -> bool:
        if self.owner_id is None:
            return True
        if str(interaction.user.id) == self.owner_id:
            return True
        perms = getattr(interaction.user, "guild_permissions", None)
        return bool(perms and perms.administrator)

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger, emoji="⏹️")
    async def stop_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._is_authorized(interaction):
            await interaction.response.send_message("This isn't your menu.", ephemeral=True)
            return
        self.cancel_event.set()
        button.disabled = True
        button.label = "Stopping..."
        with suppress(Exception):
            await interaction.response.edit_message(view=self)


def _parse_tool_args(fn_args) -> dict:
    if isinstance(fn_args, dict):
        return fn_args
    if isinstance(fn_args, str) and fn_args.strip():
        try:
            parsed = json.loads(fn_args)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return {}
    return {}


def _clean_summary_text(text: str, max_len: int = 60) -> str:
    cleaned = _SUMMARY_CTRL_RE.sub(" ", str(text or ""))
    cleaned = " ".join(cleaned.split()).strip().rstrip(".")
    cleaned = cleaned.replace("@", "@\u200b")
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


def _summarize_tool_call(fn_name: str, fn_args) -> str:
    """Build a hybrid live step label using the model's `summary` arg or deterministic arg fallback."""
    args = _parse_tool_args(fn_args)
    icon = _TOOL_META.get(fn_name, ("🛠️", fn_name))[0]

    if fn_name in ("generate_media", "generate_audio"):
        media_type = str(args.get("media_type", "")).lower()
        if fn_name == "generate_audio" or media_type == "audio":
            icon = "🔊"
    elif fn_name == "mcp_media" and str(args.get("server", "")).lower() == "ffmpeg":
        icon = "🎬"

    raw_summary = args.get("summary")
    if isinstance(raw_summary, str) and raw_summary.strip():
        cleaned = _clean_summary_text(raw_summary)
        if cleaned:
            return f"{icon} {cleaned}"

    if fn_name == "web_search":
        q = _clean_summary_text(str(args.get("query") or ""), max_len=42)
        return f'{icon} Searching "{q}"' if q else f"{icon} Searching the web"

    if fn_name == "fetch_webpage":
        raw_url = str(args.get("url") or "").strip()
        host = urlparse(raw_url).hostname if raw_url else None
        return f"{icon} Reading {host}" if host else f"{icon} Reading webpage"

    if fn_name == "execute_code":
        return f"{icon} Running Python script"

    if fn_name in ("generate_media", "generate_image", "generate_audio"):
        media_type = str(args.get("media_type", "image")).lower()
        if fn_name == "generate_audio" or media_type == "audio":
            return f"{icon} Generating speech"
        return f"{icon} Generating image"

    if fn_name == "forum_post":
        return f"{icon} Creating forum post"

    if fn_name == "mcp_utilities":
        server = _clean_summary_text(str(args.get("server") or ""), max_len=20)
        action = str(args.get("action") or "call").lower()
        tool = _clean_summary_text(str(args.get("tool") or ""), max_len=28)
        if action == "list" and server:
            return f"{icon} Listing {server} tools"
        if server and tool:
            return f"{icon} {server}/{tool}"
        return f"{icon} Running MCP utility"

    if fn_name == "mcp_media":
        server = str(args.get("server") or "").lower()
        tool = str(args.get("tool") or "")
        if tool == "renderChart":
            return f"{icon} Rendering chart"
        if tool == "renderDiagram":
            return f"{icon} Rendering diagram"
        if tool == "renderTable":
            return f"{icon} Rendering table"
        if server == "ffmpeg":
            return f"{icon} Processing media"
        return f"{icon} Rendering media"

    if fn_name == "read_channel":
        if args.get("pins"):
            return f"{icon} Reading pinned messages"
        q = _clean_summary_text(str(args.get("query") or ""), max_len=36)
        if q:
            return f'{icon} Searching channel for "{q}"'
        author = _clean_summary_text(str(args.get("author") or ""), max_len=28)
        if author:
            return f"{icon} Reading messages from {author}"
        return f"{icon} Reading channel history"

    if fn_name == "load_skill":
        sname = _clean_summary_text(str(args.get("name") or ""), max_len=28)
        return f"{icon} Loading {sname} skill" if sname else f"{icon} Loading skill"

    if fn_name == "cloud_sandbox":
        cmd = _clean_summary_text(str(args.get("command") or ""), max_len=36)
        first_tok = cmd.split()[0] if cmd else ""
        return (
            f"{icon} Running {first_tok} in sandbox"
            if first_tok
            else f"{icon} Running cloud sandbox"
        )

    return f"{icon} Running {fn_name}"


def _format_live_status(completed: list[str], active: list[str]) -> str:
    """Format a compact rolling progress trail capped to MAX_LIVE_STATUS_LINES."""
    if not active and not completed:
        return "* 💡 Thinking..."

    active_lines = [f"* {label}..." for label in active]
    if len(active_lines) >= MAX_LIVE_STATUS_LINES:
        kept = active_lines[: MAX_LIVE_STATUS_LINES - 1]
        overflow = len(active_lines) - len(kept)
        kept.append(f"* … and {overflow} more...")
        return "\n".join(kept)

    history_slots = MAX_LIVE_STATUS_LINES - len(active_lines)
    completed_lines = [f"✓ {label}" for label in completed[-history_slots:]]
    return "\n".join(completed_lines + active_lines)


def _format_trace_footer(tool_counts: dict[str, int], elapsed: float) -> str:
    """Format minimal Discord subtext trace (e.g. `-# Used 3 🔎 Search • 4.2s`) when tools ran."""
    if not tool_counts:
        return ""
    parts = []
    for name, count in tool_counts.items():
        icon, label = _TOOL_META.get(name, ("🛠️", name))
        parts.append(f"{count} {icon} {label}")
    return f"-# Used {', '.join(parts)} • {elapsed:.1f}s"


def _format_status_for_tools(tool_names: list[str]) -> str:
    """Create a user-friendly status update string for active tool calls."""
    if not tool_names:
        return "* 💡 Thinking..."
    return "* " + ", ".join(_summarize_tool_call(name, {}) for name in tool_names) + "..."


async def _safe_update_status(
    status_msg: discord.Message | None,
    text: str,
    *,
    view=_UNSET,
):
    """Safely edit the status indicator message if available."""
    if not status_msg:
        return
    kwargs: dict = {"content": text, "allowed_mentions": _NO_MENTIONS}
    if view is not _UNSET:
        kwargs["view"] = view
    try:
        await status_msg.edit(**kwargs)
    except TypeError:
        # Support lightweight test mocks whose edit() only accepts content.
        with suppress(Exception):
            await status_msg.edit(content=text)
    except Exception as e:
        print(f"[Agent] Status message edit failed: {e}")


async def _await_with_cancel(coro, cancel_event: asyncio.Event):
    """Await `coro` while aborting promptly if `cancel_event` fires."""
    if cancel_event.is_set():
        coro.close()
        raise _AgentStoppedError()

    work_task = asyncio.create_task(coro)
    cancel_task = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait({work_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
        if cancel_task in done and not work_task.done():
            work_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await work_task
            raise _AgentStoppedError()
        return work_task.result()
    finally:
        if not cancel_task.done():
            cancel_task.cancel()
            with suppress(asyncio.CancelledError):
                await cancel_task


def _flatten_tool_history(messages: list) -> list:
    """Convert tool-call/response messages into plain assistant/user text
    so the request can be made without a `tools` parameter."""
    flattened = []
    for msg in messages:
        if not isinstance(msg, dict):
            flattened.append(msg)
            continue
        role = msg.get("role")

        if role == "tool":
            tool_name = msg.get("name", "tool")
            content = wrap_untrusted_tool_output(tool_name, str(msg.get("content", "")))
            flattened.append(
                {
                    "role": "user",
                    "content": f"[Tool Result for {tool_name}]:\n{content}",
                }
            )

        elif role == "assistant" and msg.get("tool_calls"):
            content = msg.get("content") or ""
            if content.strip():
                flattened.append({"role": "assistant", "content": content})
            else:
                names = ", ".join(
                    c.get("function", {}).get("name", "tool")
                    for c in msg["tool_calls"]
                    if isinstance(c, dict)
                )
                flattened.append(
                    {
                        "role": "assistant",
                        "content": f"[Invoked tools: {names}]",
                    }
                )
        else:
            flattened.append(msg)
    return flattened


async def run_agent_loop(
    chosen_key: str,
    base_messages: list,
    user_params: dict,
    status_message: discord.Message | None = None,
    bot: discord.Client | None = None,
    channel: object | None = None,
) -> dict:
    """Run the multi-step tool loop up to MAX_STEPS / MAX_LOOP_SECONDS until a final reply."""
    start_time = time.perf_counter()
    model_info = MODELS.get(chosen_key, MODELS[FALLBACK_MODEL_KEY])
    model_used = model_info["id"]

    tooling_setting = user_params.get("tooling", "Auto")
    enabled_tool_names = set(resolve_enabled_tool_names(tooling_setting, AGENT_TOOLS))
    active_tools = [t for t in AGENT_TOOLS if t["function"]["name"] in enabled_tool_names]

    supports_tools = bool(model_info.get("tools", False)) and bool(active_tools)

    messages = [dict(m) if isinstance(m, dict) else m for m in base_messages]

    payload = {
        "messages": messages,
        "temperature": user_params.get("temperature", 0.7),
        "top_p": user_params.get("top_p", 1),
        "max_completion_tokens": user_params.get(
            "max_completion_tokens", DEFAULT_MAX_COMPLETION_TOKENS
        ),
    }

    reasoning_val = user_params.get("reasoning", "none")
    if model_info.get("reasoning_effort"):
        if (
            model_info.get("id") in ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
            and reasoning_val == "none"
        ):
            # Groq's gpt-oss models only accept low/medium/high and reject "none"
            pass
        else:
            payload["reasoning_effort"] = reasoning_val

    if supports_tools:
        payload["tools"] = active_tools
        payload["tool_choice"] = "auto"

    allowed_tool_names = {
        t["function"]["name"] for t in active_tools if isinstance(t, dict) and "function" in t
    }

    turn_id = f"turn_{uuid.uuid4().hex[:12]}"
    context = {
        "files": [],
        "bot": bot,
        "user_id": user_params.get("user_id"),
        "channel": channel,
        "status_message_id": getattr(status_message, "id", None),
        "tainted": False,
        "turn_id": turn_id,
    }
    tainted_by: list[str] = []
    tool_counts: dict[str, int] = {}
    completed_summaries: list[str] = []
    final_text = ""
    terminated_normally = False
    stopped_by_user = False
    length_retried = False

    cancel_event = asyncio.Event()
    stop_view: AgentStopView | None = (
        AgentStopView(user_params.get("user_id"), cancel_event)
        if status_message is not None
        else None
    )

    usage_token = current_usage_user_id.set(
        str(user_params["user_id"]) if user_params.get("user_id") is not None else None
    )

    deadline = start_time + MAX_LOOP_SECONDS

    async def _call_provider_step(step_payload: dict, *, allow_wrapup: bool = False) -> tuple:
        remaining = deadline - time.perf_counter()
        if allow_wrapup:
            step_timeout = min(30.0, DEFAULT_PROVIDER_TIMEOUT)
        else:
            step_timeout = min(DEFAULT_PROVIDER_TIMEOUT, max(5.0, remaining))
        timeout_tok = current_request_timeout.set(step_timeout)
        try:
            return await _await_with_cancel(call_provider(chosen_key, step_payload), cancel_event)
        finally:
            current_request_timeout.reset(timeout_tok)

    async def _run_single_dispatch(fn_name: str, fn_args) -> str:
        if cancel_event.is_set():
            raise _AgentStoppedError()
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return "Error: Agent turn time limit reached before executing this tool."
        try:
            tool_output, _ = await _await_with_cancel(
                asyncio.wait_for(
                    dispatch_tool_call(fn_name, fn_args, context),
                    timeout=max(1.0, remaining),
                ),
                cancel_event,
            )
        except TimeoutError:
            return (
                f"Error: Tool '{fn_name}' timed out because the agent turn time limit was reached."
            )
        return (
            wrap_untrusted_tool_output(fn_name, str(tool_output))
            if fn_name in UNTRUSTED_OUTPUT_TOOLS
            else str(tool_output)
        )

    try:
        for step in range(MAX_STEPS):
            if cancel_event.is_set():
                stopped_by_user = True
                break

            if step > 0 and time.perf_counter() >= deadline:
                print(
                    f"[Agent] Wall-clock deadline ({MAX_LOOP_SECONDS}s) reached before step {step + 1}."
                )
                break

            try:
                resp, used_id = await _call_provider_step(payload)
                model_used = used_id
            except _AgentStoppedError:
                stopped_by_user = True
                break
            except Exception as e:
                print(f"[Agent] Provider call failed at step {step + 1}: {e}")
                final_text = f"⚠️ Inference error encountered: {str(e)}"
                break

            # Keep local tool-capability state aligned when call_provider falls back to another model.
            if used_id != model_info["id"]:
                fb_info = next((v for v in MODELS.values() if v.get("id") == used_id), None)
                if fb_info is not None:
                    model_info = fb_info
                    if not fb_info.get("tools", False):
                        supports_tools = False
                        payload.pop("tools", None)
                        payload.pop("tool_choice", None)

            choices = resp.get("choices", [])
            if not choices:
                final_text = "⚠️ Empty response received from provider."
                break

            choice0 = choices[0]
            finish_reason = choice0.get("finish_reason")
            assistant_message = choice0.get("message", {})
            content = assistant_message.get("content") or ""
            tool_calls = assistant_message.get("tool_calls") or []

            # Retry once without max_completion_tokens when hidden reasoning consumes the whole cap.
            if (
                (not tool_calls or not supports_tools)
                and finish_reason == "length"
                and not content.strip()
                and not length_retried
                and (deadline - time.perf_counter()) > 10.0
            ):
                length_retried = True
                retry_payload = dict(payload)
                retry_payload.pop("max_completion_tokens", None)
                try:
                    retry_resp, retry_used = await _call_provider_step(retry_payload)
                    model_used = retry_used
                    retry_choices = retry_resp.get("choices", [])
                    if retry_choices:
                        choice0 = retry_choices[0]
                        finish_reason = choice0.get("finish_reason")
                        assistant_message = choice0.get("message", {})
                        content = assistant_message.get("content") or ""
                        tool_calls = assistant_message.get("tool_calls") or []
                except _AgentStoppedError:
                    stopped_by_user = True
                    break
                except Exception as e:
                    print(f"[Agent] Empty length-cutoff retry failed: {e}")

            assistant_turn = {
                "role": "assistant",
                "content": content if content else None,
            }
            if tool_calls:
                assistant_turn["tool_calls"] = tool_calls
            payload["messages"].append(assistant_turn)

            if not tool_calls or not supports_tools:
                if finish_reason == "length":
                    if content.strip():
                        final_text = content.rstrip() + LENGTH_TRUNCATION_NOTICE
                    else:
                        final_text = "⚠️ Response cut off — token limit reached."
                else:
                    final_text = content
                terminated_normally = True
                break

            valid_calls = [tc for tc in tool_calls if isinstance(tc, dict)]
            step_summaries = [
                _summarize_tool_call(
                    tc.get("function", {}).get("name", "unknown"),
                    tc.get("function", {}).get("arguments"),
                )
                for tc in valid_calls
            ]
            status_text = _format_live_status(completed_summaries, step_summaries)
            await _safe_update_status(status_message, status_text, view=stop_view)

            # Batch contiguous read-only calls concurrently while preserving exact taint ordering.
            idx = 0
            try:
                while idx < len(valid_calls):
                    if cancel_event.is_set():
                        raise _AgentStoppedError()

                    tc = valid_calls[idx]
                    fn_info = tc.get("function", {})
                    fn_name = fn_info.get("name", "")

                    if fn_name in allowed_tool_names and fn_name in READ_ONLY_TOOLS:
                        batch = []
                        while idx < len(valid_calls):
                            btc = valid_calls[idx]
                            bfn = btc.get("function", {}).get("name", "")
                            if bfn not in allowed_tool_names or bfn not in READ_ONLY_TOOLS:
                                break
                            batch.append(btc)
                            idx += 1

                        batch_tasks = []
                        batch_meta = []
                        for btc in batch:
                            call_id = btc.get("id") or f"call_{uuid.uuid4().hex[:8]}"
                            bfn_info = btc.get("function", {})
                            bfn_name = bfn_info.get("name", "")
                            bfn_args = bfn_info.get("arguments", "{}")
                            bfn_args_str = (
                                json.dumps(bfn_args)
                                if isinstance(bfn_args, dict)
                                else str(bfn_args if bfn_args is not None else "{}")
                            )
                            print(
                                f"[Agent] Step {step + 1} invoking tool: {bfn_name}({bfn_args_str[:100]}...)"
                            )
                            tool_counts[bfn_name] = tool_counts.get(bfn_name, 0) + 1
                            batch_meta.append(
                                (call_id, bfn_name, _summarize_tool_call(bfn_name, bfn_args))
                            )
                            batch_tasks.append(_run_single_dispatch(bfn_name, bfn_args))

                        batch_outputs = await asyncio.gather(*batch_tasks)
                        for (call_id, bfn_name, b_summary), tool_content in zip(
                            batch_meta, batch_outputs, strict=True
                        ):
                            completed_summaries.append(b_summary)
                            if bfn_name in TAINT_SOURCE_TOOLS:
                                tainted_by.append(bfn_name)
                                context["tainted"] = True
                            payload["messages"].append(
                                {
                                    "role": "tool",
                                    "tool_call_id": call_id,
                                    "name": bfn_name,
                                    "content": tool_content,
                                }
                            )
                        continue

                    call_id = tc.get("id") or f"call_{uuid.uuid4().hex[:8]}"
                    fn_args = fn_info.get("arguments", "{}")
                    fn_args_str = (
                        json.dumps(fn_args)
                        if isinstance(fn_args, dict)
                        else str(fn_args if fn_args is not None else "{}")
                    )
                    print(
                        f"[Agent] Step {step + 1} invoking tool: {fn_name}({fn_args_str[:100]}...)"
                    )

                    if fn_name not in allowed_tool_names:
                        tool_content = f"Error: Tool '{fn_name}' is disabled or not available."
                    elif fn_name in TAINT_BLOCKED_TOOLS and tainted_by:
                        tool_content = (
                            f"Error: '{fn_name}' cannot be invoked in the same turn after reading "
                            "external content. Ask the user to confirm in a separate message if they "
                            "want a forum post created."
                        )
                    else:
                        tool_counts[fn_name] = tool_counts.get(fn_name, 0) + 1
                        tool_content = await _run_single_dispatch(fn_name, fn_args)
                        completed_summaries.append(_summarize_tool_call(fn_name, fn_args))
                        if fn_name in TAINT_SOURCE_TOOLS:
                            tainted_by.append(fn_name)
                            context["tainted"] = True

                    payload["messages"].append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": fn_name,
                            "content": tool_content,
                        }
                    )
                    idx += 1
            except _AgentStoppedError:
                stopped_by_user = True
                break

        if stopped_by_user:
            if not final_text:
                final_text = "⏹️ Stopped."
        elif not terminated_normally and supports_tools and not final_text:
            await _safe_update_status(
                status_message,
                _format_live_status(completed_summaries, ["📝 Finalizing response"]),
                view=stop_view,
            )
            final_payload = dict(payload)
            final_payload.pop("tools", None)
            final_payload.pop("tool_choice", None)
            final_payload["messages"] = _flatten_tool_history(list(payload["messages"])) + [
                {
                    "role": "user",
                    "content": "Summarize your findings so far into a final response for the user based on the tool outputs above.",
                }
            ]
            try:
                resp, used_id = await _call_provider_step(final_payload, allow_wrapup=True)
                model_used = used_id
                if resp.get("choices"):
                    f_choice = resp["choices"][0]
                    f_content = f_choice["message"].get("content") or ""
                    if f_choice.get("finish_reason") == "length" and f_content.strip():
                        final_text = f_content.rstrip() + LENGTH_TRUNCATION_NOTICE
                    else:
                        final_text = f_content
                else:
                    final_text = "*(Agent reached maximum steps but received no final response)*"
            except _AgentStoppedError:
                stopped_by_user = True
                final_text = "⏹️ Stopped."
            except Exception as e:
                final_text = f"*(Agent reached maximum steps ({MAX_STEPS}) but encountered an error finalizing response: {e})*"
    finally:
        if stop_view is not None:
            stop_view.stop()
        current_usage_user_id.reset(usage_token)

    elapsed = time.perf_counter() - start_time
    trace_footer = _format_trace_footer(tool_counts, elapsed)
    print(
        f"[Agent] Loop finished in {elapsed:.2f}s using {model_used}. Generated {len(context.get('files', []))} files."
    )

    if final_text and trace_footer:
        display_response = f"{final_text.rstrip()}\n\n{trace_footer}"
    else:
        display_response = f"{final_text}\n" if final_text else ""

    return {
        "raw_response": final_text,
        "display_response": display_response,
        "trace_footer": trace_footer,
        "tool_counts": tool_counts,
        "stopped": stopped_by_user,
        "files": context.get("files", []),
        "ui_payload": context.get("ui_payload"),
        "model_used": model_used,
        "elapsed": elapsed,
    }
