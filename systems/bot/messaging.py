# systems/bot/messaging.py
"""Discord message chunking, status editing, reply extraction, and shared UI history helpers."""

from __future__ import annotations

import discord

NO_MENTIONS = discord.AllowedMentions.none()

FAILS = [
    "001 Empty Find",
    "002 Image Fail",
    "003 Unknown Function",
    "004 Error Request",
    "005 Time Out",
    "006 Unknown Message",
    "007 Invalid Code",
    "008 Empty Response",
    "009 Broken Pipe",
]

_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def first_image_url_from_message(msg: discord.Message) -> str | None:
    """Return the first image attachment or embed image URL from a Discord message."""
    for att in getattr(msg, "attachments", None) or []:
        ctype = (getattr(att, "content_type", None) or "").lower()
        fname = (getattr(att, "filename", None) or "").lower()
        if ctype.startswith("image") or fname.endswith(_IMAGE_EXTS):
            url = getattr(att, "url", None)
            if url:
                return str(url)
    for emb in getattr(msg, "embeds", None) or []:
        img = getattr(emb, "image", None)
        url = getattr(img, "url", None) if img else None
        if url and str(url).startswith(("http://", "https://")):
            return str(url)
    return None


async def extract_reply_context(message: discord.Message) -> tuple[str | None, str | None]:
    """Resolve a replied-to Discord message into (context_prefix, replied_image_url)."""
    ref = getattr(message, "reference", None)
    if not ref:
        return None, None

    ref_msg = getattr(ref, "resolved", None)
    if ref_msg is None or isinstance(ref_msg, discord.DeletedReferencedMessage):
        ref_id = getattr(ref, "message_id", None)
        if not ref_id or not hasattr(message.channel, "fetch_message"):
            return None, None
        try:
            ref_msg = await message.channel.fetch_message(ref_id)
        except Exception:
            return None, None

    if not ref_msg or not hasattr(ref_msg, "author"):
        return None, None

    author = (
        getattr(ref_msg.author, "display_name", None)
        or getattr(ref_msg.author, "name", None)
        or "Someone"
    )
    ref_text = " ".join(str(getattr(ref_msg, "content", "") or "").split())[:500]
    ref_img = first_image_url_from_message(ref_msg)

    if ref_text and ref_img:
        prefix = f'[Replying to {author}: "{ref_text}" | Replied image: {ref_img}]'
    elif ref_text:
        prefix = f'[Replying to {author}: "{ref_text}"]'
    elif ref_img:
        prefix = f"[Replying to {author}'s image: {ref_img}]"
    else:
        return None, None

    return prefix, ref_img


def format_assistant_history(raw: str, ui_view=None) -> str:
    """Append a compact UI state summary when an assistant turn renders an interactive view."""
    if ui_view is None:
        return raw
    ui_summary = ui_view.summarize_for_history()
    return f"{raw}\n{ui_summary}" if raw else ui_summary


def split_message(message, limit=2000):
    if not message:
        return ["*(Empty response)*"]
    chunks = []
    while message:
        if len(message) <= limit:
            chunks.append(message)
            break
        split_index = message.rfind("\n", 0, limit)
        if split_index == -1:
            split_index = message.rfind(" ", 0, limit)
        if split_index == -1:
            split_index = limit
        chunks.append(message[:split_index])
        message = message[split_index:].lstrip()
    return chunks


async def send_long_message(
    channel,
    content,
    reference=None,
    mention_author=False,
    file=None,
    files=None,
    embed=None,
    view=None,
):
    sent_messages = []
    chunks = split_message(content)
    if not chunks:
        chunks = [None] if embed is not None else ["*(Empty response)*"]
    for i, chunk in enumerate(chunks):
        if i == 0:
            kwargs = {
                "content": chunk,
                "reference": reference,
                "mention_author": mention_author,
                "allowed_mentions": NO_MENTIONS,
            }
            if files:
                kwargs["files"] = files
            elif file:
                kwargs["file"] = file
            if embed is not None:
                kwargs["embed"] = embed
            if view is not None:
                kwargs["view"] = view
            msg = await channel.send(**kwargs)
            sent_messages.append(msg)
        else:
            msg = await channel.send(content=chunk, allowed_mentions=NO_MENTIONS)
            sent_messages.append(msg)
    return sent_messages


async def send_status(channel, text):
    try:
        return await channel.send(text, allowed_mentions=NO_MENTIONS)
    except Exception as e:
        print("send_status:", e)
        return None


async def reply_via_status(status_msg, channel, text) -> list[int]:
    """Edit the status message with `text`, falling back to a new message."""
    if status_msg:
        try:
            try:
                await status_msg.edit(content=text, view=None, allowed_mentions=NO_MENTIONS)
            except TypeError:
                await status_msg.edit(content=text, allowed_mentions=NO_MENTIONS)
            return [status_msg.id]
        except Exception as e:
            print("reply_via_status edit failed:", e)
    msg = await channel.send(text, allowed_mentions=NO_MENTIONS)
    return [msg.id]


async def edit_status(msg, text):
    if not msg:
        return
    try:
        await msg.edit(content=text, allowed_mentions=NO_MENTIONS)
    except Exception as e:
        print("edit_status:", e)
