# systems/ai/functions/channel_reader.py
"""Read-only current-channel message history, search, and pins reader for the agent loop."""

from __future__ import annotations

import inspect
import re
from collections.abc import Iterable
from typing import Any

import discord

DEFAULT_LIMIT = 25
MAX_LIMIT = 50
FILTER_SCAN_LIMIT = 150
MAX_MSG_CHARS = 400
MAX_OUTPUT_CHARS = 5500

_MENTION_ID_RE = re.compile(r"^<@!?(\d+)>$")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")


def _clean_inline(text: Any, max_len: int = MAX_MSG_CHARS) -> str:
    cleaned = _CTRL_RE.sub("", str(text or ""))
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


def _normalize_author_filter(raw: str | None) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    m = _MENTION_ID_RE.match(text)
    if m:
        return m.group(1)
    return text.lstrip("@").strip().lower()


def _matches_author(msg: Any, author_filter: str) -> bool:
    author = getattr(msg, "author", None)
    if author is None:
        return False
    if str(getattr(author, "id", "")) == author_filter:
        return True
    for attr in ("name", "display_name", "global_name", "nick"):
        val = getattr(author, attr, None)
        if val and author_filter in str(val).lower():
            return True
    return False


def _embed_snippets(msg: Any) -> list[str]:
    snippets: list[str] = []
    for emb in getattr(msg, "embeds", None) or []:
        title = _clean_inline(getattr(emb, "title", ""), max_len=80)
        desc = _clean_inline(getattr(emb, "description", ""), max_len=140)
        if title and desc:
            snippets.append(f"{title} — {desc}")
        elif title:
            snippets.append(title)
        elif desc:
            snippets.append(desc)
    return snippets


def _matches_query(msg: Any, query_lower: str) -> bool:
    content = getattr(msg, "content", None) or ""
    if query_lower in content.lower():
        return True
    for att in getattr(msg, "attachments", None) or []:
        fname = getattr(att, "filename", None) or ""
        if query_lower in fname.lower():
            return True
    for emb in getattr(msg, "embeds", None) or []:
        for attr in ("title", "description"):
            val = getattr(emb, attr, None) or ""
            if query_lower in val.lower():
                return True
        for field in getattr(emb, "fields", None) or []:
            if query_lower in str(getattr(field, "name", "") or "").lower():
                return True
            if query_lower in str(getattr(field, "value", "") or "").lower():
                return True
    return False


def _format_message(msg: Any) -> str:
    created = getattr(msg, "created_at", None)
    ts = created.strftime("%Y-%m-%d %H:%M") if created is not None else "unknown-time"

    author = getattr(msg, "author", None)
    author_name = (
        getattr(author, "display_name", None) or getattr(author, "name", None) or "unknown"
    )
    author_label = _clean_inline(author_name, max_len=48)
    if getattr(author, "bot", False):
        author_label += " [bot]"

    msg_id = getattr(msg, "id", "")
    prefix = f"[{ts}] @{author_label} (id:{msg_id})"

    reply_tag = ""
    ref = getattr(msg, "reference", None)
    if ref is not None:
        resolved = getattr(ref, "resolved", None)
        ref_author = getattr(resolved, "author", None) if resolved is not None else None
        if ref_author is not None:
            ref_name = _clean_inline(
                getattr(ref_author, "display_name", None)
                or getattr(ref_author, "name", None)
                or "user",
                max_len=32,
            )
            reply_tag = f" (replying to @{ref_name})"
        elif getattr(ref, "message_id", None):
            reply_tag = f" (replying to id:{ref.message_id})"

    parts: list[str] = []
    text = _clean_inline(getattr(msg, "content", ""), max_len=MAX_MSG_CHARS)
    if text:
        parts.append(text)

    attachments = getattr(msg, "attachments", None) or []
    if attachments:
        names = [_clean_inline(getattr(a, "filename", "file"), max_len=60) for a in attachments[:5]]
        extra = f" +{len(attachments) - 5} more" if len(attachments) > 5 else ""
        parts.append(f"[attachments: {', '.join(names)}{extra}]")

    embeds = _embed_snippets(msg)
    if embeds:
        parts.append(f"[embed: {' | '.join(embeds[:2])}]")

    stickers = getattr(msg, "stickers", None) or []
    if stickers:
        s_names = [_clean_inline(getattr(s, "name", "sticker"), max_len=40) for s in stickers[:3]]
        parts.append(f"[stickers: {', '.join(s_names)}]")

    poll = getattr(msg, "poll", None)
    if poll is not None and getattr(poll, "question", None):
        parts.append(f"[poll: {_clean_inline(poll.question, max_len=100)}]")

    body = " ".join(parts) if parts else "(empty message)"
    return f"{prefix}{reply_tag}: {body}"


def _channel_label(channel: Any) -> str:
    if isinstance(channel, discord.DMChannel):
        return "DM"
    name = getattr(channel, "name", None)
    return f"#{name}" if name else "this channel"


async def read_channel_history(
    channel: Any,
    *,
    limit: int = DEFAULT_LIMIT,
    query: str | None = None,
    author: str | None = None,
    pins: bool = False,
    before_id: str | int | None = None,
    exclude_message_ids: Iterable[int] | None = None,
) -> str:
    """Fetch and format recent, filtered, or pinned messages from the current channel only."""
    if channel is None:
        return "Error: Channel context is unavailable for this request."

    guild = getattr(channel, "guild", None)
    if guild is not None and hasattr(channel, "permissions_for"):
        me = getattr(guild, "me", None)
        if me is not None:
            perms = channel.permissions_for(me)
            if not getattr(perms, "read_message_history", True) or not getattr(
                perms, "view_channel", True
            ):
                return f"Error: Missing permission to read message history in {_channel_label(channel)}."

    try:
        clamped_limit = int(limit)
    except (TypeError, ValueError):
        clamped_limit = DEFAULT_LIMIT
    clamped_limit = max(1, min(MAX_LIMIT, clamped_limit))

    query_clean = str(query or "").strip()
    query_lower = query_clean.lower()
    author_filter = _normalize_author_filter(author)
    exclude_set = {int(mid) for mid in (exclude_message_ids or []) if mid is not None}

    before_obj = None
    if before_id is not None and str(before_id).strip() and not pins:
        try:
            before_int = int(str(before_id).strip())
            if before_int <= 0:
                raise ValueError
            before_obj = discord.Object(id=before_int)
        except ValueError:
            return f"Error: Invalid before_id '{before_id}'. Must be a numeric Discord message ID."

    matched: list[Any] = []
    scanned = 0

    try:
        if pins:
            if not hasattr(channel, "pins"):
                return f"Error: Pinned messages are not supported in {_channel_label(channel)}."
            pins_res = channel.pins()
            if inspect.isawaitable(pins_res):
                raw_pins = await pins_res
            else:
                raw_pins = [m async for m in pins_res]

            for msg in raw_pins:
                scanned += 1
                if getattr(msg, "id", None) in exclude_set:
                    continue
                if author_filter and not _matches_author(msg, author_filter):
                    continue
                if query_lower and not _matches_query(msg, query_lower):
                    continue
                matched.append(msg)
                if len(matched) >= clamped_limit:
                    break
        else:
            if not hasattr(channel, "history"):
                return f"Error: Message history is not supported in {_channel_label(channel)}."
            scan_limit = FILTER_SCAN_LIMIT if (query_lower or author_filter) else clamped_limit
            # Request a small buffer when skipping excluded IDs so the caller still gets `limit` rows.
            if exclude_set and not (query_lower or author_filter):
                scan_limit = min(FILTER_SCAN_LIMIT, clamped_limit + len(exclude_set))

            async for msg in channel.history(limit=scan_limit, before=before_obj):
                scanned += 1
                if getattr(msg, "id", None) in exclude_set:
                    continue
                if author_filter and not _matches_author(msg, author_filter):
                    continue
                if query_lower and not _matches_query(msg, query_lower):
                    continue
                matched.append(msg)
                if len(matched) >= clamped_limit:
                    break
    except discord.Forbidden:
        return f"Error: Permission denied when reading {_channel_label(channel)}."
    except discord.HTTPException as exc:
        return f"Error: Discord API error reading {_channel_label(channel)}: {exc}"

    label = _channel_label(channel)
    if not matched:
        scope = "pinned messages" if pins else f"{scanned} scanned message(s)"
        filters = []
        if query_clean:
            filters.append(f'query="{query_clean}"')
        if author_filter:
            filters.append(f'author="{author}"')
        filter_str = f" matching {', '.join(filters)}" if filters else ""
        return f"No messages found in {label}{filter_str} ({scope})."

    # Present oldest -> newest so the conversation reads chronologically.
    matched.sort(key=lambda m: getattr(m, "id", 0))

    lines = [_format_message(m) for m in matched]

    oldest_id = getattr(matched[0], "id", "")
    newest_id = getattr(matched[-1], "id", "")
    kind = "pinned message(s)" if pins else "message(s)"
    filter_bits = []
    if query_clean:
        filter_bits.append(f'query="{query_clean}"')
    if author_filter:
        filter_bits.append(f'author="{author}"')
    if before_obj is not None:
        filter_bits.append(f"before_id={before_obj.id}")
    filter_note = f" | filters: {', '.join(filter_bits)}" if filter_bits else ""
    scan_note = f" (scanned {scanned})" if (query_lower or author_filter) and not pins else ""

    header = (
        f"{label} — {len(matched)} {kind}{scan_note}{filter_note}\n"
        f"Range: oldest id:{oldest_id} -> newest id:{newest_id}"
    )

    # Keep the newest lines if total output exceeds MAX_OUTPUT_CHARS.
    budget = MAX_OUTPUT_CHARS - len(header) - 64
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        cost = len(line) + 1
        if used + cost > budget and kept:
            break
        kept.append(line)
        used += cost
    kept.reverse()

    trimmed_count = len(lines) - len(kept)
    trim_note = (
        f"\n… ({trimmed_count} older message(s) omitted for length)" if trimmed_count else ""
    )
    return f"{header}{trim_note}\n" + "\n".join(kept)
