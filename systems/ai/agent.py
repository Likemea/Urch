# Urch/agent.py

import asyncio
import json
import time
import uuid

import discord

from systems.ai.functions.dispatcher import dispatch_tool_call
from systems.ai.functions.tools_schema import AGENT_TOOLS
from systems.ai.prompts import resolve_enabled_tool_names, wrap_untrusted_tool_output
from systems.ai.providers import FALLBACK_MODEL_KEY, MODELS, call_provider
from systems.ai.usage import current_usage_user_id

MAX_STEPS = 5
MAX_LOOP_SECONDS = 55.0

# Reading untrusted external content taints the turn and blocks public forum posting.
TAINT_SOURCE_TOOLS = frozenset({"web_search", "fetch_webpage", "mcp_utilities"})
TAINT_BLOCKED_TOOLS = frozenset({"forum_post"})
READ_ONLY_TOOLS = frozenset({"web_search", "fetch_webpage", "mcp_utilities"})
UNTRUSTED_OUTPUT_TOOLS = frozenset(
    {"web_search", "fetch_webpage", "mcp_utilities", "execute_code", "cloud_sandbox"}
)


def _format_status_for_tools(tool_names: list[str]) -> str:
    """Creates a user-friendly status update string for active tool calls."""
    if not tool_names:
        return "* 💡 Thinking..."

    parts = []
    for name in tool_names:
        if name == "web_search":
            parts.append("🔎 Searching")
        elif name == "fetch_webpage":
            parts.append("🌐 Reading page")
        elif name == "execute_code":
            parts.append("🐍 Running script")
        elif name in ["generate_media", "generate_image", "generate_audio"]:
            parts.append("🎨 Generating media")
        elif name == "forum_post":
            parts.append("📌 Creating forum post")
        elif name == "mcp_utilities":
            parts.append("🧰 Running MCP utility")
        elif name == "mcp_media":
            parts.append("📊 Rendering media")
        elif name == "cloud_sandbox":
            parts.append("☁️ Running cloud sandbox")
        else:
            parts.append(f"🛠️ Executing {name}")

    return "* " + ", ".join(parts) + "..."


async def _safe_update_status(status_msg: discord.Message | None, text: str):
    """Safely edits the status indicator message if available."""
    if not status_msg:
        return
    try:
        await status_msg.edit(content=text)
    except Exception as e:
        print(f"[Agent] Status message edit failed: {e}")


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
) -> dict:
    """
    Executes a loop
    Iterates up to MAX_STEPS = 5 times resolving tool calls until the model
    produces a final response.
    """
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
        "max_completion_tokens": user_params.get("max_completion_tokens", 1000),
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

    context = {
        "files": [],
        "bot": bot,
        "user_id": user_params.get("user_id"),
        "tainted": False,
    }
    tainted_by: list[str] = []
    final_text = ""
    terminated_normally = False
    usage_token = current_usage_user_id.set(
        str(user_params["user_id"]) if user_params.get("user_id") is not None else None
    )

    deadline = start_time + MAX_LOOP_SECONDS

    async def _run_single_dispatch(fn_name: str, fn_args) -> str:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return "Error: Agent turn time limit reached before executing this tool."
        try:
            tool_output, _ = await asyncio.wait_for(
                dispatch_tool_call(fn_name, fn_args, context),
                timeout=max(1.0, remaining),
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
            if step > 0 and time.perf_counter() >= deadline:
                print(
                    f"[Agent] Wall-clock deadline ({MAX_LOOP_SECONDS}s) reached before step {step + 1}."
                )
                break

            try:
                resp, used_id = await call_provider(chosen_key, payload)
                model_used = used_id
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

            assistant_message = choices[0].get("message", {})
            content = assistant_message.get("content") or ""
            tool_calls = assistant_message.get("tool_calls") or []

            assistant_turn = {
                "role": "assistant",
                "content": content if content else None,
            }
            if tool_calls:
                assistant_turn["tool_calls"] = tool_calls
            payload["messages"].append(assistant_turn)

            if not tool_calls or not supports_tools:
                final_text = content
                terminated_normally = True
                break

            valid_calls = [tc for tc in tool_calls if isinstance(tc, dict)]
            tool_names = [tc.get("function", {}).get("name", "unknown") for tc in valid_calls]
            status_text = _format_status_for_tools(tool_names)
            await _safe_update_status(status_message, status_text)

            # Batch contiguous read-only calls concurrently while preserving exact taint ordering.
            idx = 0
            while idx < len(valid_calls):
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
                        batch_meta.append((call_id, bfn_name))
                        batch_tasks.append(_run_single_dispatch(bfn_name, bfn_args))

                    batch_outputs = await asyncio.gather(*batch_tasks)
                    for (call_id, bfn_name), tool_content in zip(
                        batch_meta, batch_outputs, strict=True
                    ):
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
                print(f"[Agent] Step {step + 1} invoking tool: {fn_name}({fn_args_str[:100]}...)")

                if fn_name not in allowed_tool_names:
                    tool_content = f"Error: Tool '{fn_name}' is disabled or not available."
                elif fn_name in TAINT_BLOCKED_TOOLS and tainted_by:
                    tool_content = (
                        f"Error: '{fn_name}' cannot be invoked in the same turn after reading "
                        "external content. Ask the user to confirm in a separate message if they "
                        "want a forum post created."
                    )
                else:
                    tool_content = await _run_single_dispatch(fn_name, fn_args)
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

        if not terminated_normally and supports_tools and not final_text:
            await _safe_update_status(status_message, "* 📝 Responding")
            final_payload = dict(payload)
            final_payload.pop("tools", None)
            final_payload.pop("tool_choice", None)
            final_payload["messages"] = _flatten_tool_history(list(payload["messages"])) + [
                {
                    "role": "user",
                    "content": "Summarize your findings so far into a final, comprehensive response for the user based on the tool outputs above.",
                }
            ]
            try:
                resp, used_id = await call_provider(chosen_key, final_payload)
                model_used = used_id
                if resp.get("choices"):
                    final_text = resp["choices"][0]["message"].get("content") or ""
                else:
                    final_text = "*(Agent reached maximum steps but received no final response)*"
            except Exception as e:
                final_text = f"*(Agent reached maximum steps ({MAX_STEPS}) but encountered an error finalizing response: {e})*"
    finally:
        current_usage_user_id.reset(usage_token)

    elapsed = time.perf_counter() - start_time
    print(
        f"[Agent] Loop finished in {elapsed:.2f}s using {model_used}. Generated {len(context.get('files', []))} files."
    )

    return {
        "raw_response": final_text,
        "display_response": f"{final_text}\n" if final_text else "",
        "files": context.get("files", []),
        "model_used": model_used,
        "elapsed": elapsed,
    }
