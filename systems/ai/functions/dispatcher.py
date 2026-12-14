# Urch/functions/dispatcher.py
"""
Asynchronous executor and dispatcher mapping LLM function calls to tool implementations.
Manages argument parsing, execution safety, and delivery queue attachments.
"""

import json
import os
from typing import Any

from systems.ai.catalog import DEFAULT_IMAGE_MODEL, catalog
from systems.ai.cloud_sandbox import cloud_sandbox_manager
from systems.ai.functions.audio_gen import generate_audio
from systems.ai.functions.channel_reader import read_channel_history
from systems.ai.functions.code_interpreter import run_sandboxed_python
from systems.ai.functions.forum_post import create_forum_post
from systems.ai.functions.generative_ui import build_generative_ui
from systems.ai.functions.image_gen import aspect_ratio_to_dims, generate_image
from systems.ai.functions.web_fetch import fetch_webpage
from systems.ai.functions.web_search import web_search
from systems.ai.mcp_client import MCP_SERVERS, mcp_client
from systems.ai.quota import compute_quota, format_exhausted_notice
from systems.ai.skills import skill_registry
from systems.bot.safeguard import check_safeguard, evaluate_safeguard, is_unsafe_verdict
from systems.game.utils import get_user_ai_params

_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def _queue_files(context: dict, new_files: list[Any]) -> list[str]:
    """Append Discord File objects to context['files'], deduplicating colliding filenames."""
    queued = context.setdefault("files", [])
    existing = {
        str(getattr(f, "filename", "")).lower() for f in queued if getattr(f, "filename", None)
    }
    names: list[str] = []
    for f in new_files:
        fname = str(getattr(f, "filename", "") or "").strip()
        if fname:
            if fname.lower() in existing:
                stem, ext = os.path.splitext(fname)
                idx = 2
                while f"{stem}_{idx}{ext}".lower() in existing:
                    idx += 1
                fname = f"{stem}_{idx}{ext}"
                f.filename = fname
            existing.add(fname.lower())
            names.append(fname)
        queued.append(f)
    return names


def _attachment_hint(filenames: list[str]) -> str:
    imgs = [f"attachment://{n}" for n in filenames if n.lower().endswith(_IMAGE_EXTS)]
    if not imgs:
        return ""
    return f" Embed in render_ui via: {', '.join(imgs)}."


async def _load_user_media_prefs(context: dict) -> dict:
    uid = context.get("user_id")
    if not uid:
        return {}
    try:
        return await get_user_ai_params(str(uid))
    except Exception:
        return {}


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
                queued_names = _queue_files(context, generated_files)
                hint = _attachment_hint(queued_names)
                if hint:
                    output_text = f"{output_text}\n{hint.strip()}"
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

                user_prefs = await _load_user_media_prefs(context)
                saved_voice = user_prefs.get("tts_voice", "Auto")
                saved_tts = user_prefs.get("tts_model", "Auto")
                voice = args.get("voice") or (
                    saved_voice if saved_voice and saved_voice != "Auto" else "nova"
                )
                speed = args.get("speed", 1.0)
                model = args.get("model") or (
                    saved_tts if saved_tts and saved_tts != "Auto" else "openai/tts-1"
                )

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

                user_prefs = await _load_user_media_prefs(context)
                saved_img_model = user_prefs.get("image_model", "Auto")
                saved_ratio = user_prefs.get("image_aspect_ratio", "Auto")

                source_image = args.get("image_url") or args.get("image")
                raw_model = args.get("model")
                if raw_model:
                    model = raw_model
                elif source_image:
                    if saved_img_model and "nano-banana" in str(saved_img_model):
                        model = saved_img_model
                    else:
                        model = "nano-banana-2.1"
                elif saved_img_model and saved_img_model != "Auto":
                    model = saved_img_model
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
                        img_entry = catalog.resolve_image_entry(model)
                        quota_fallback_note = f" ({format_exhausted_notice(q_status, fallback_label='used free model')})"

                ratio = args.get("aspect_ratio") or (
                    saved_ratio if saved_ratio and saved_ratio != "Auto" else None
                )
                gen_kwargs: dict[str, Any] = {
                    "prompt": prompt,
                    "model": model,
                    "image": source_image,
                    "aspect_ratio": ratio,
                    "user_id": context.get("user_id"),
                    "feature": "agent_image",
                }
                if ratio and img_entry.get("provider") != "vertex":
                    mapped_dims = aspect_ratio_to_dims(ratio)
                    if mapped_dims:
                        gen_kwargs["width"], gen_kwargs["height"] = mapped_dims

                discord_file = await generate_image(**gen_kwargs)
                if discord_file:
                    queued_names = _queue_files(context, [discord_file])
                    hint = _attachment_hint(queued_names)
                    output_text = (
                        f"Successfully generated '{prompt}' using '{model}'{quota_fallback_note}. "
                        f"The image has been attached to the delivery queue.{hint}"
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
                queued_names = _queue_files(context, generated_files)
                hint = _attachment_hint(queued_names)
                if hint:
                    output_text = f"{output_text}\n{hint.strip()}"
            return output_text, generated_files or None

        elif tool_name == "cloud_sandbox":
            command = str(args.get("command") or "")
            template = str(args.get("template") or "pollinations")
            timeout = args.get("timeout", 30)
            files_map = args.get("files")
            output_files = args.get("output_files")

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

            exported_files: list[Any] = []
            output_text = await cloud_sandbox_manager.run(
                command,
                template=template,
                timeout=timeout,
                files=files_map if isinstance(files_map, dict) else None,
                output_files=output_files if isinstance(output_files, list) else None,
                collected_files=exported_files,
                user_id=context.get("user_id"),
                turn_id=context.get("turn_id"),
            )
            if exported_files:
                _queue_files(context, exported_files)
            return output_text, exported_files or None

        elif tool_name == "read_channel":
            channel = context.get("channel")
            exclude_ids = []
            status_msg_id = context.get("status_message_id")
            if status_msg_id is not None:
                exclude_ids.append(status_msg_id)
            output_text = await read_channel_history(
                channel,
                limit=args.get("limit", 25),
                query=args.get("query"),
                author=args.get("author"),
                pins=bool(args.get("pins", False)),
                before_id=args.get("before_id"),
                exclude_message_ids=exclude_ids or None,
            )
            return output_text, None

        elif tool_name == "render_ui":
            allowed_attachments = {
                str(f.filename)
                for f in (context.get("files") or [])
                if getattr(f, "filename", None)
            }
            try:
                embed, view = build_generative_ui(
                    args,
                    owner_id=context.get("user_id"),
                    allowed_attachments=allowed_attachments,
                )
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
