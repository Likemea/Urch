# Urch/functions/dispatcher.py
"""
Asynchronous executor and dispatcher mapping LLM function calls to tool implementations.
Manages argument parsing, execution safety, and delivery queue attachments.
"""

import json
from typing import Any

from systems.ai.catalog import DEFAULT_IMAGE_MODEL, catalog
from systems.ai.cloud_sandbox import cloud_sandbox_manager
from systems.ai.functions.audio_gen import generate_audio
from systems.ai.functions.code_interpreter import run_sandboxed_python
from systems.ai.functions.forum_post import create_forum_post
from systems.ai.functions.generative_ui import build_generative_ui
from systems.ai.functions.image_gen import generate_image
from systems.ai.functions.web_fetch import fetch_webpage
from systems.ai.functions.web_search import web_search
from systems.ai.mcp_client import MCP_SERVERS, mcp_client
from systems.ai.quota import compute_quota, format_exhausted_notice
from systems.ai.skills import skill_registry
from systems.bot.safeguard import check_safeguard, evaluate_safeguard, is_unsafe_verdict


async def dispatch_tool_call(tool_name: str, arguments_json: str, context: dict) -> tuple[str, Any]:
    """
    Parses arguments, routes to appropriate function, and returns (result_text, optional_file_object).
    Context dict holds shared state (e.g., 'files' list for Discord attachments, 'bot' reference).
    """
    if isinstance(arguments_json, dict):
        args = arguments_json
    else:
        try:
            args = json.loads(arguments_json) if arguments_json else {}
        except Exception:
            return "Error: Invalid JSON arguments provided.", None

    if not isinstance(args, dict):
        return "Error: Invalid JSON arguments provided. Expected an object.", None

    # Strip UI-only step summary before dispatching to downstream tool implementations.
    args = dict(args)
    args.pop("summary", None)

    try:
        if tool_name == "load_skill":
            skill_name = str(args.get("name") or "").strip()
            skill = skill_registry.get(skill_name)
            if not skill:
                avail = ", ".join(skill_registry.names()) or "none"
                return f"Error: Unknown skill '{skill_name}'. Available skills: {avail}", None
            return f'<skill name="{skill.name}">\n{skill.body}\n</skill>', None

        elif tool_name == "web_search":
            query = args.get("query", "")
            max_results = args.get("max_results", 3)
            try:
                max_results = int(max_results)
            except (ValueError, TypeError):
                max_results = 3
            max_results = max(1, min(10, max_results))
            output_text = await web_search(query, max_results=max_results)
            return output_text, None

        elif tool_name == "fetch_webpage":
            url = args.get("url", "")
            output_text = await fetch_webpage(url)
            return output_text, None

        elif tool_name == "execute_code":
            code = args.get("code", "")
            output_text, generated_files = await run_sandboxed_python(code)
            if generated_files:
                context.setdefault("files", []).extend(generated_files)
            return output_text, generated_files

        elif tool_name in ["generate_media", "generate_image", "generate_audio"]:
            media_type = str(args.get("media_type", "image")).lower()
            if tool_name == "generate_image":
                media_type = "image"
            elif tool_name == "generate_audio":
                media_type = "audio"

            bot = context.get("bot")
            safeguard_func = (
                getattr(bot, "check_safeguard", check_safeguard) if bot else check_safeguard
            )

            if media_type == "audio":
                input_text = args.get("input") or args.get("prompt", "")
                if not input_text:
                    return "Error: 'input' argument is required when media_type is 'audio'.", None

                safeguard_result = await evaluate_safeguard(
                    safeguard_func, [], str(input_text), "", fail_closed=True
                )
                if is_unsafe_verdict(safeguard_result):
                    reason = safeguard_result.get("reasoning", "Content flagged as unsafe.")
                    policy = safeguard_result.get("violated_policy", "Unspecified policy.")
                    return (
                        f"Error: Audio generation blocked by safeguard policy ({policy}): {reason}",
                        None,
                    )

                voice = args.get("voice", "nova")
                speed = args.get("speed", 1.0)
                model = args.get("model", "openai/tts-1")

                discord_file = await generate_audio(
                    input_text=input_text,
                    voice=voice,
                    speed=speed,
                    model=model,
                    user_id=context.get("user_id"),
                    feature="agent_audio",
                )
                if discord_file:
                    context.setdefault("files", []).append(discord_file)
                    output_text = (
                        f"Successfully generated speech using '{model}', voice '{voice}', "
                        f"speed {speed} for text: '{input_text[:100]}...'. "
                        f"The audio file has been attached to the delivery queue."
                    )
                    return output_text, discord_file
                else:
                    return (
                        f"Error: Failed to generate audio using model '{model}' due to API error.",
                        None,
                    )

            elif media_type == "image":
                prompt = args.get("prompt") or args.get("input", "")
                if not prompt:
                    return "Error: 'prompt' argument is required when media_type is 'image'.", None

                safeguard_result = await evaluate_safeguard(
                    safeguard_func, [], str(prompt), "", fail_closed=True
                )
                if is_unsafe_verdict(safeguard_result):
                    reason = safeguard_result.get("reasoning", "Content flagged as unsafe.")
                    policy = safeguard_result.get("violated_policy", "Unspecified policy.")
                    return (
                        f"Error: Image generation blocked by safeguard policy ({policy}): {reason}",
                        None,
                    )

                source_image = args.get("image_url") or args.get("image")
                raw_model = args.get("model")
                if raw_model:
                    model = raw_model
                elif source_image:
                    model = "nano-banana-2.1"
                else:
                    model = DEFAULT_IMAGE_MODEL

                quota_fallback_note = ""
                img_entry = catalog.resolve_image_entry(model)
                if img_entry.get("access_tier") not in ("free", "external"):
                    allowed_q, q_status = await compute_quota.can_use_metered(
                        context.get("user_id")
                    )
                    if not allowed_q:
                        model = DEFAULT_IMAGE_MODEL
                        quota_fallback_note = f" ({format_exhausted_notice(q_status, fallback_label='used free model')})"

                discord_file = await generate_image(
                    prompt=prompt,
                    model=model,
                    image=source_image,
                    aspect_ratio=args.get("aspect_ratio"),
                    user_id=context.get("user_id"),
                    feature="agent_image",
                )
                if discord_file:
                    context.setdefault("files", []).append(discord_file)
                    output_text = (
                        f"Successfully generated '{prompt}' using '{model}'{quota_fallback_note}."
                        f"The image has been attached to the delivery queue."
                    )
                    return output_text, discord_file
                else:
                    return (
                        f"Error: Failed to generate image using '{model}' due to API error.",
                        None,
                    )
            else:
                return (
                    f"Error: Unsupported media_type '{media_type}'. Valid media types are 'image' or 'audio'.",
                    None,
                )

        elif tool_name == "forum_post":
            title = args.get("title", "")
            description = args.get("description", "")
            tag = args.get("tag", None)

            bot = context.get("bot")
            if not bot:
                try:
                    import main

                    bot = getattr(main, "bot", None)
                except Exception:
                    bot = None

            user_id = context.get("user_id")
            result_str, thread = await create_forum_post(
                bot=bot, title=title, description=description, tag=tag, user_id=user_id
            )
            return result_str, thread

        elif tool_name in ("mcp_utilities", "mcp_media"):
            expected_group = "utilities" if tool_name == "mcp_utilities" else "media"
            server = str(args.get("server") or "").strip().lower()
            action = str(args.get("action") or "call").strip().lower()
            target_tool = args.get("tool")
            tool_args = args.get("arguments")
            if isinstance(tool_args, str):
                try:
                    tool_args = json.loads(tool_args)
                except Exception:
                    tool_args = {}
            if tool_args is not None and not isinstance(tool_args, dict):
                return "Error: 'arguments' must be a JSON object.", None

            srv_cfg = MCP_SERVERS.get(server)
            if not srv_cfg or srv_cfg.get("group") != expected_group:
                valid = [k for k, v in MCP_SERVERS.items() if v.get("group") == expected_group]
                return (
                    f"Error: Server '{server}' is not valid for {tool_name}. Valid: {', '.join(valid)}.",
                    None,
                )

            if action == "list":
                desc = await mcp_client.describe_server(
                    server, str(target_tool) if target_tool else None
                )
                return desc, None

            if not target_tool:
                desc = await mcp_client.describe_server(server)
                return f"Error: 'tool' name is required for action='call'.\n\n{desc}", None

            if tool_name == "mcp_media":
                bot = context.get("bot")
                safeguard_func = (
                    getattr(bot, "check_safeguard", check_safeguard) if bot else check_safeguard
                )
                preview = json.dumps(tool_args or {})[:1500]
                sg = await evaluate_safeguard(
                    safeguard_func, [], f"{server}/{target_tool}: {preview}", "", fail_closed=True
                )
                if is_unsafe_verdict(sg):
                    reason = sg.get("reasoning", "Content flagged as unsafe.")
                    policy = sg.get("violated_policy", "Unspecified policy.")
                    return (
                        f"Error: Media MCP blocked by safeguard policy ({policy}): {reason}",
                        None,
                    )

            output_text, generated_files = await mcp_client.call_tool(
                server,
                str(target_tool),
                tool_args or {},
                user_id=context.get("user_id"),
                feature=f"mcp_{server}",
                attach_media=(tool_name == "mcp_media"),
                turn_id=context.get("turn_id"),
            )
            if generated_files:
                context.setdefault("files", []).extend(generated_files)
            return output_text, generated_files or None

        elif tool_name == "cloud_sandbox":
            command = str(args.get("command") or "")
            template = str(args.get("template") or "pollinations")
            timeout = args.get("timeout", 30)
            files_map = args.get("files")

            bot = context.get("bot")
            safeguard_func = (
                getattr(bot, "check_safeguard", check_safeguard) if bot else check_safeguard
            )
            eval_text = (
                "[Authorized isolated ephemeral cloud sandbox command — evaluate only for malware, "
                "exploits, reverse shells, cryptominers, network attacks, or abuse]\n"
                f"{command}"
            )
            if isinstance(files_map, dict) and files_map:
                eval_text += "\n" + json.dumps(files_map)[:1000]
            sg = await evaluate_safeguard(safeguard_func, [], eval_text, "", fail_closed=True)
            if is_unsafe_verdict(sg):
                reason = sg.get("reasoning", "Command flagged as unsafe.")
                policy = sg.get("violated_policy", "Unspecified policy.")
                return (
                    f"Error: Cloud sandbox blocked by safeguard policy ({policy}): {reason}",
                    None,
                )

            output_text = await cloud_sandbox_manager.run(
                command,
                template=template,
                timeout=timeout,
                files=files_map if isinstance(files_map, dict) else None,
                user_id=context.get("user_id"),
                turn_id=context.get("turn_id"),
            )
            return output_text, None

        elif tool_name == "render_ui":
            bot = context.get("bot")
            safeguard_func = (
                getattr(bot, "check_safeguard", check_safeguard) if bot else check_safeguard
            )
            preview = json.dumps(args, ensure_ascii=False)[:1800]
            sg = await evaluate_safeguard(
                safeguard_func, [], f"render_ui: {preview}", "", fail_closed=False
            )
            if is_unsafe_verdict(sg):
                reason = sg.get("reasoning", "UI content flagged as unsafe.")
                policy = sg.get("violated_policy", "Unspecified policy.")
                return (
                    f"Error: Interactive UI blocked by safeguard policy ({policy}): {reason}",
                    None,
                )

            try:
                embed, view = build_generative_ui(args, owner_id=context.get("user_id"))
            except ValueError as ve:
                return f"Error: Invalid render_ui spec: {ve}", None

            prev_payload = context.get("ui_payload")
            if isinstance(prev_payload, dict) and prev_payload.get("view") is not None:
                prev_payload["view"].stop()

            context["ui_payload"] = {"embed": embed, "view": view}
            page_count = len(view.pages)
            comp_count = len(view.children)
            return (
                f"Interactive UI queued ({page_count} page(s), {comp_count} active control(s), "
                f"public={view.public}). Keep your final text brief and do not repeat the embed.",
                view,
            )

        else:
            return f"Error: Unknown tool '{tool_name}'.", None

    except Exception as e:
        return f"Error executing tool '{tool_name}': {str(e)}", None
