# systems/bot/events.py
"""Discord chat, reaction, and Generative UI callback event handlers."""

from __future__ import annotations

import discord

from systems.ai.devlog import ai_request_context
from systems.ai.functions.generative_ui import register_ui_callback_handler
from systems.ai.prompts import format_speaker_message, strip_speaker_prefix
from systems.bot import chat as chat_mod
from systems.bot.messaging import (
    FAILS,
    NO_MENTIONS,
    extract_reply_context,
    format_assistant_history,
    reply_via_status,
    send_long_message,
    send_status,
    split_message,
)
from systems.bot.safeguard import check_safeguard, evaluate_safeguard, is_unsafe_verdict
from systems.game.utils import (
    append_message_for_context,
    check_reaction_permission,
    delete_message_from_history,
    get_context_for_message,
    get_message_ids_for_reply,
    get_messages_for_context,
    get_original_author_for_message,
    update_message_in_history,
)

_bot = None


async def generate_response(*args, **kwargs):
    """Indirection wrapper so tests can patch `events.generate_response` cleanly."""
    return await chat_mod.generate_response(*args, **kwargs)


async def on_message(message: discord.Message):
    bot = _bot
    if bot is None or message.author == bot.user:
        return

    if bot.user in message.mentions or isinstance(message.channel, discord.DMChannel):
        has_image = (
            message.attachments
            and message.attachments[0].content_type
            and message.attachments[0].content_type.startswith("image")
        )
        has_text = bool(message.content.strip())

        if not has_image and not has_text:
            return

        user_id_str = str(message.author.id)
        is_dm = isinstance(message.channel, discord.DMChannel)
        channel_id = str(message.channel.id)
        guild_id = str(message.guild.id) if message.guild else None

        # Check rate limiter BEFORE sending status or appending to history.
        allowed, wait_time, reason = bot.rate_limiter.peek(user_id_str)
        if not allowed:
            if wait_time > 0:
                await message.channel.send(f"⏳ Slow down! Try again in {wait_time:.1f}s.")
            else:
                await message.channel.send(reason or "⛔ Requests are temporarily paused.")
            return

        async with message.channel.typing():
            try:
                image_url = None
                speaker_name = getattr(message.author, "display_name", None) or getattr(
                    message.author, "name", None
                )
                reply_prefix, reply_image_url = await extract_reply_context(message)

                if has_image:
                    image_url = message.attachments[0].url
                    raw_prompt = message.content.strip() or "Please describe the image."
                elif reply_image_url:
                    image_url = reply_image_url
                    raw_prompt = message.content.strip() or "Please describe the replied image."
                else:
                    raw_prompt = message.content.strip()

                prompt = f"{reply_prefix}\n{raw_prompt}" if reply_prefix else raw_prompt
                stored_prompt = prompt if is_dm else format_speaker_message(speaker_name, prompt)
                stored_content = (
                    f"[Image: {image_url}] {stored_prompt}" if image_url else stored_prompt
                )
                await append_message_for_context(
                    user_id_str,
                    is_dm,
                    "user",
                    stored_content,
                    guild_id,
                    channel_id=channel_id,
                    message_ids=[message.id],
                    author_id=message.author.id,
                )

                messages_copy = await get_messages_for_context(
                    user_id_str, is_dm, guild_id, channel_id=channel_id
                )

                status_msg = await send_status(message.channel, "<:urch:1441878088332869783>")

                with ai_request_context(
                    user_id=user_id_str,
                    guild_id=guild_id,
                    channel_id=channel_id,
                ):
                    response = await generate_response(
                        prompt,
                        messages_copy,
                        user_id_str,
                        image_url=image_url,
                        user=message.author,
                        channel=message.channel,
                        guild=message.guild,
                        stream=False,
                        message_obj=message,
                        status_message=status_msg,
                    )

                    if response and "raw_response" in response:
                        raw = response["raw_response"]
                        trace_footer = response.get("trace_footer") or ""
                        rendered = (
                            f"{raw.rstrip()}\n\n{trace_footer}"
                            if (raw and trace_footer)
                            else (raw or trace_footer)
                        )
                        files_to_send = response.get("files", [])
                        ui_payload = response.get("ui_payload")
                        ui_embed = ui_payload.get("embed") if isinstance(ui_payload, dict) else None
                        ui_view = ui_payload.get("view") if isinstance(ui_payload, dict) else None

                        if response.get("stopped"):
                            if ui_view is not None:
                                ui_view.stop()
                            await reply_via_status(
                                status_msg, message.channel, rendered or "⏹️ Stopped."
                            )
                            return

                        blocked = bool(response.get("blocked"))
                        if not blocked:
                            recent_context = messages_copy[-5:-1] if len(messages_copy) > 1 else []
                            eval_out = format_assistant_history(raw, ui_view)
                            safeguard_result = await evaluate_safeguard(
                                check_safeguard, recent_context, prompt, eval_out, fail_closed=False
                            )
                            blocked = is_unsafe_verdict(safeguard_result)

                        if blocked:
                            if ui_view is not None:
                                ui_view.stop()
                            warning_text = "Sorry, something went wrong. Please try again."

                            sent_ids = await reply_via_status(
                                status_msg, message.channel, warning_text
                            )

                            await append_message_for_context(
                                user_id_str,
                                is_dm,
                                "assistant",
                                warning_text,
                                guild_id,
                                channel_id=channel_id,
                                message_ids=sent_ids,
                                author_id=user_id_str,
                            )
                            return

                        if files_to_send:
                            if status_msg:
                                try:
                                    await status_msg.delete()
                                except Exception:
                                    pass
                            sent_msgs = await send_long_message(
                                message.channel,
                                content=rendered,
                                reference=message,
                                mention_author=False,
                                files=files_to_send,
                                embed=ui_embed,
                                view=ui_view,
                            )
                            if ui_view is not None and sent_msgs:
                                ui_view.message = sent_msgs[0]
                            sent_ids = [m.id for m in sent_msgs]
                        else:
                            chunks = split_message(rendered)
                            if not chunks:
                                chunks = [""] if ui_embed is not None else ["*(Empty response)*"]
                            try:
                                if status_msg:
                                    edit_kwargs = {
                                        "content": chunks[0],
                                        "view": ui_view,
                                        "allowed_mentions": NO_MENTIONS,
                                    }
                                    if ui_embed is not None:
                                        edit_kwargs["embed"] = ui_embed
                                    try:
                                        await status_msg.edit(**edit_kwargs)
                                    except TypeError:
                                        await status_msg.edit(
                                            content=chunks[0], allowed_mentions=NO_MENTIONS
                                        )
                                    if ui_view is not None:
                                        ui_view.message = status_msg
                                    sent_msgs = [status_msg]
                                    for chunk in chunks[1:]:
                                        extra_msg = await message.channel.send(
                                            content=chunk, allowed_mentions=NO_MENTIONS
                                        )
                                        sent_msgs.append(extra_msg)
                                    sent_ids = [m.id for m in sent_msgs]
                                else:
                                    sent_msgs = await send_long_message(
                                        message.channel,
                                        content=rendered,
                                        reference=message,
                                        mention_author=False,
                                        embed=ui_embed,
                                        view=ui_view,
                                    )
                                    if ui_view is not None and sent_msgs:
                                        ui_view.message = sent_msgs[0]
                                    sent_ids = [m.id for m in sent_msgs]
                            except Exception:
                                sent_msgs = await send_long_message(
                                    message.channel,
                                    content=rendered,
                                    reference=message,
                                    mention_author=False,
                                    embed=ui_embed,
                                    view=ui_view,
                                )
                                if ui_view is not None and sent_msgs:
                                    ui_view.message = sent_msgs[0]
                                sent_ids = [m.id for m in sent_msgs]

                        await append_message_for_context(
                            user_id_str,
                            is_dm,
                            "assistant",
                            format_assistant_history(raw, ui_view),
                            guild_id,
                            channel_id=channel_id,
                            message_ids=sent_ids,
                            author_id=user_id_str,
                        )
                        return

                    if response and "error" in response:
                        err = response["error"]
                        await reply_via_status(status_msg, message.channel, err)
                    return

                fallback_text = FAILS[3]
                sent_ids = await reply_via_status(status_msg, message.channel, fallback_text)
                await append_message_for_context(
                    user_id_str,
                    is_dm,
                    "assistant",
                    fallback_text,
                    guild_id,
                    channel_id=channel_id,
                    message_ids=sent_ids,
                    author_id=user_id_str,
                )

            except Exception as e:
                print("Urch response error:", e)
                try:
                    await message.channel.send(
                        f"⚠️ Error: {e}", reference=message, mention_author=False
                    )
                except Exception:
                    pass

    await bot.process_commands(message)


async def handle_generative_ui_callback(
    *,
    interaction: discord.Interaction,
    view,
    prompt: str,
    in_place: bool = True,
):
    """Feed an `ask_urch` UI interaction back into the same channel/DM conversation context."""
    channel = interaction.channel
    if channel is None:
        return

    user = interaction.user
    user_id_str = str(user.id)
    is_dm = isinstance(channel, discord.DMChannel)
    guild = interaction.guild
    guild_id = str(guild.id) if guild else None
    channel_id = str(channel.id) if not is_dm else None
    source_msg = getattr(view, "message", None) or interaction.message

    user_entry = prompt if is_dm else format_speaker_message(user.display_name, prompt)

    with ai_request_context(
        user_id=user_id_str,
        guild_id=guild_id,
        channel_id=channel_id,
    ):
        context_msgs = await get_messages_for_context(
            user_id_str, is_dm, guild_id, channel_id=channel_id
        )
        messages_copy = list(context_msgs)
        messages_copy.append({"role": "user", "content": user_entry})

        await append_message_for_context(
            user_id_str,
            is_dm,
            "user",
            user_entry,
            guild_id,
            channel_id=channel_id,
            message_ids=[source_msg.id] if source_msg else None,
            author_id=user_id_str,
        )

        async with channel.typing():
            response = await generate_response(
                prompt=prompt,
                conversation_history=messages_copy,
                user_id=user_id_str,
                user=user,
                channel=channel,
                guild=guild,
                status_message=None,
                stream=False,
            )

        if not response or "raw_response" not in response:
            err_msg = (
                response.get("error")
                if isinstance(response, dict) and response.get("error")
                else "Sorry, something went wrong. Please try again."
            )
            await interaction.followup.send(err_msg, ephemeral=True, allowed_mentions=NO_MENTIONS)
            return

        raw = response["raw_response"]
        trace_footer = response.get("trace_footer") or ""
        rendered = (
            f"{raw.rstrip()}\n\n{trace_footer}" if (raw and trace_footer) else (raw or trace_footer)
        )
        files_to_send = response.get("files", [])
        ui_payload = response.get("ui_payload")
        ui_embed = ui_payload.get("embed") if isinstance(ui_payload, dict) else None
        ui_view = ui_payload.get("view") if isinstance(ui_payload, dict) else None

        blocked = bool(response.get("blocked"))
        if not blocked:
            recent_context = messages_copy[-5:-1] if len(messages_copy) > 1 else []
            eval_out = format_assistant_history(raw, ui_view)
            safeguard_result = await evaluate_safeguard(
                check_safeguard, recent_context, prompt, eval_out, fail_closed=False
            )
            blocked = is_unsafe_verdict(safeguard_result)

        if blocked:
            if ui_view is not None:
                ui_view.stop()
            await interaction.followup.send(
                "Sorry, something went wrong. Please try again.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        sent_ids: list[int] = []
        if in_place and ui_embed is not None and not files_to_send and source_msg is not None:
            view.stop()
            chunks = split_message(rendered)
            first_chunk = chunks[0] if chunks else ""
            try:
                await source_msg.edit(
                    content=first_chunk,
                    embed=ui_embed,
                    view=ui_view,
                    allowed_mentions=NO_MENTIONS,
                )
                if ui_view is not None:
                    ui_view.message = source_msg
                sent_ids = [source_msg.id]
                for chunk in chunks[1:]:
                    extra_msg = await channel.send(content=chunk, allowed_mentions=NO_MENTIONS)
                    sent_ids.append(extra_msg.id)
            except Exception:
                sent_msgs = await send_long_message(
                    channel,
                    content=rendered,
                    reference=source_msg,
                    mention_author=False,
                    embed=ui_embed,
                    view=ui_view,
                )
                if ui_view is not None and sent_msgs:
                    ui_view.message = sent_msgs[0]
                sent_ids = [m.id for m in sent_msgs]
        else:
            sent_msgs = await send_long_message(
                channel,
                content=rendered,
                reference=source_msg,
                mention_author=False,
                files=files_to_send or None,
                embed=ui_embed,
                view=ui_view,
            )
            if ui_view is not None and sent_msgs:
                ui_view.message = sent_msgs[0]
            sent_ids = [m.id for m in sent_msgs]

        await append_message_for_context(
            user_id_str,
            is_dm,
            "assistant",
            format_assistant_history(raw, ui_view),
            guild_id,
            channel_id=channel_id,
            message_ids=sent_ids,
            author_id=user_id_str,
        )


async def on_message_edit(before, after):
    # Keep conversation_history immutable after recording so edited messages cannot silently poison context.
    return


async def on_message_delete(message: discord.Message):
    bot = _bot
    if bot is None or message.author == bot.user:
        return

    is_dm = isinstance(message.channel, discord.DMChannel)
    user_id_str = str(message.author.id)
    guild_id = str(message.guild.id) if message.guild else None
    channel_id = str(message.channel.id) if not is_dm else None

    await delete_message_from_history(
        user_id_str, is_dm, guild_id, message.id, channel_id=channel_id
    )


async def on_raw_reaction_add(payload):
    bot = _bot
    if bot is None or payload.user_id == bot.user.id:
        return

    channel = bot.get_channel(payload.channel_id)
    if not channel:
        try:
            channel = await bot.fetch_channel(payload.channel_id)
        except discord.Forbidden:
            return

    try:
        message = await channel.fetch_message(payload.message_id)
    except discord.NotFound:
        return

    if message.author.id != bot.user.id:
        return

    is_dm = isinstance(channel, discord.DMChannel)
    reactor_id = payload.user_id
    reactor_id_str = str(reactor_id)
    channel_id = str(channel.id) if not is_dm else None
    guild_id = str(payload.guild_id) if payload.guild_id else None

    orig_author_id = await get_original_author_for_message(
        reactor_id_str, is_dm, guild_id, message.id, channel_id=channel_id
    )
    if not orig_author_id and message.reference and message.reference.resolved:
        ref_msg = message.reference.resolved
        if hasattr(ref_msg, "author") and ref_msg.author:
            orig_author_id = str(ref_msg.author.id)
    user_id_str = str(orig_author_id) if orig_author_id else reactor_id_str

    emoji = str(payload.emoji)

    if emoji == "❌":
        try:
            allowed = False
            if is_dm:
                allowed = True
            elif payload.member and payload.member.guild_permissions.administrator:
                allowed = True

            if not allowed:
                allowed = await check_reaction_permission(
                    user_id_str, is_dm, guild_id, message.id, reactor_id, channel_id=channel_id
                )

            if allowed:
                deleted_ids = await delete_message_from_history(
                    user_id_str, is_dm, guild_id, message.id, channel_id=channel_id
                )
                target_ids = set(deleted_ids) if deleted_ids else {message.id}
                target_ids.add(message.id)
                for mid in target_ids:
                    try:
                        if mid == message.id:
                            await message.delete()
                        else:
                            m_chunk = await channel.fetch_message(mid)
                            await m_chunk.delete()
                    except Exception:
                        pass

        except Exception as e:
            print(f"Error handling delete reaction: {e}")

    elif emoji == "♻️":
        try:
            allowed = False
            if is_dm:
                allowed = True
            elif payload.member and payload.member.guild_permissions.administrator:
                allowed = True
            if not allowed:
                allowed = await check_reaction_permission(
                    user_id_str, is_dm, guild_id, message.id, reactor_id, channel_id=channel_id
                )

            if allowed:
                if not is_dm:
                    await message.remove_reaction(payload.emoji, discord.Object(id=reactor_id))
                prompt, context = await get_context_for_message(
                    user_id_str, is_dm, guild_id, message.id, channel_id=channel_id
                )

                if prompt and context is not None:
                    image_url = None
                    if prompt.startswith("[Image: ") and "] " in prompt:
                        img_part, raw_p = prompt.split("] ", 1)
                        image_url = img_part[len("[Image: ") :]
                        prompt_to_send = strip_speaker_prefix(raw_p)
                    elif prompt.startswith("[Image attached] "):
                        prompt_to_send = strip_speaker_prefix(prompt[len("[Image attached] ") :])
                    else:
                        prompt_to_send = strip_speaker_prefix(prompt)

                    context.append({"role": "user", "content": prompt})

                    target_uid_int = int(user_id_str) if str(user_id_str).isdigit() else reactor_id
                    user_obj = bot.get_user(target_uid_int) or await bot.fetch_user(target_uid_int)

                    old_ids = await get_message_ids_for_reply(
                        user_id_str, is_dm, guild_id, message.id, channel_id=channel_id
                    )
                    for old_mid in old_ids:
                        if old_mid != message.id:
                            try:
                                extra_msg = await channel.fetch_message(old_mid)
                                await extra_msg.delete()
                            except Exception:
                                pass

                    response = await generate_response(
                        prompt_to_send,
                        context,
                        user_id_str,
                        image_url=image_url,
                        user=user_obj,
                        channel=channel,
                        guild=message.guild,
                        stream=False,
                        message_obj=message,
                    )

                    if response and "raw_response" in response:
                        if response.get("streamed"):
                            return

                        new_content = response.get("display_response", response.get("raw_response"))
                        raw = response["raw_response"]
                        files_to_send = response.get("files", [])
                        ui_payload = response.get("ui_payload")
                        ui_embed = ui_payload.get("embed") if isinstance(ui_payload, dict) else None
                        ui_view = ui_payload.get("view") if isinstance(ui_payload, dict) else None

                        if response.get("stopped"):
                            if ui_view is not None:
                                ui_view.stop()
                            await message.edit(
                                content=(new_content or "⏹️ Stopped.").strip(),
                                attachments=[],
                                embed=None,
                                view=None,
                                allowed_mentions=NO_MENTIONS,
                            )
                            return

                        blocked = bool(response.get("blocked"))
                        if not blocked:
                            recent_context = context[-7:-1] if len(context) > 1 else []
                            eval_out = format_assistant_history(raw, ui_view)
                            safeguard_result = await evaluate_safeguard(
                                check_safeguard,
                                recent_context,
                                prompt_to_send,
                                eval_out,
                                fail_closed=False,
                            )
                            blocked = is_unsafe_verdict(safeguard_result)

                        if blocked:
                            if ui_view is not None:
                                ui_view.stop()
                            warning_text = "Sorry, something went wrong. Please try again."
                            await message.edit(
                                content=warning_text,
                                attachments=[],
                                embed=None,
                                view=None,
                                allowed_mentions=NO_MENTIONS,
                            )
                            await update_message_in_history(
                                user_id_str,
                                is_dm,
                                guild_id,
                                message.id,
                                warning_text,
                                channel_id=channel_id,
                            )
                            return

                        if not new_content or not new_content.strip():
                            new_content = "" if ui_embed is not None else FAILS[7]

                        sent_ids = [message.id]
                        chunks = split_message(new_content)
                        if not chunks:
                            chunks = [""] if ui_embed is not None else ["*(Empty response)*"]

                        if files_to_send:
                            try:
                                await message.edit(
                                    content=chunks[0],
                                    attachments=files_to_send,
                                    embed=ui_embed,
                                    view=ui_view,
                                    allowed_mentions=NO_MENTIONS,
                                )
                            except Exception:
                                await message.edit(
                                    content=chunks[0],
                                    attachments=[],
                                    embed=ui_embed,
                                    view=ui_view,
                                    allowed_mentions=NO_MENTIONS,
                                )
                                extra_file_msg = await message.channel.send(
                                    files=files_to_send,
                                    reference=message,
                                    mention_author=False,
                                    allowed_mentions=NO_MENTIONS,
                                )
                                sent_ids.append(extra_file_msg.id)
                        else:
                            await message.edit(
                                content=chunks[0],
                                attachments=[],
                                embed=ui_embed,
                                view=ui_view,
                                allowed_mentions=NO_MENTIONS,
                            )
                        if ui_view is not None:
                            ui_view.message = message

                        for chunk in chunks[1:]:
                            extra_msg = await message.channel.send(
                                content=chunk,
                                reference=message,
                                mention_author=False,
                                allowed_mentions=NO_MENTIONS,
                            )
                            sent_ids.append(extra_msg.id)

                        await update_message_in_history(
                            user_id_str,
                            is_dm,
                            guild_id,
                            message.id,
                            format_assistant_history(raw, ui_view),
                            new_message_ids=sent_ids,
                            channel_id=channel_id,
                        )
                    else:
                        await message.edit(
                            content=f"⚠️ Regeneration failed: {response.get('error', 'Unknown')}",
                            attachments=[],
                            view=None,
                            allowed_mentions=NO_MENTIONS,
                        )
                else:
                    await message.channel.send(
                        "⚠️ Could not find context for regeneration (message might be too old).",
                        delete_after=5,
                    )

        except Exception as e:
            print(f"Error handling regenerate reaction: {e}")
            try:
                await message.channel.send(f"⚠️ Error: {e}", delete_after=5)
            except Exception:
                pass


def register_events(bot) -> None:
    """Bind `bot`, register Discord event listeners, and wire the Generative UI callback."""
    global _bot
    _bot = bot
    chat_mod.bind_bot(bot)
    bot.event(on_message)
    bot.event(on_message_edit)
    bot.event(on_message_delete)
    bot.event(on_raw_reaction_add)
    register_ui_callback_handler(handle_generative_ui_callback)
