# tests/ai/test_channel_reader.py
"""Unit tests for the read_channel tool, dispatcher, and agent safety wiring."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest

from systems.ai.agent import (
    _TOOL_META,
    READ_ONLY_TOOLS,
    TAINT_SOURCE_TOOLS,
    UNTRUSTED_OUTPUT_TOOLS,
    _summarize_tool_call,
)
from systems.ai.functions.channel_reader import (
    FILTER_SCAN_LIMIT,
    MAX_LIMIT,
    MAX_OUTPUT_CHARS,
    read_channel_history,
)
from systems.ai.functions.dispatcher import dispatch_tool_call
from systems.ai.functions.tools_schema import AGENT_TOOLS
from systems.bot.commands.settings import AVAILABLE_TOOLS


def _make_author(uid: int, name: str, display_name: str | None = None, *, bot: bool = False):
    return SimpleNamespace(
        id=uid,
        name=name,
        display_name=display_name or name,
        global_name=display_name or name,
        nick=None,
        bot=bot,
    )


def _make_msg(
    msg_id: int,
    content: str = "",
    *,
    author=None,
    created_at=None,
    attachments=None,
    embeds=None,
    reference=None,
):
    return SimpleNamespace(
        id=msg_id,
        content=content,
        author=author or _make_author(1, "alice", "Alice"),
        created_at=created_at or datetime(2026, 12, 13, 12, 0, tzinfo=UTC),
        attachments=attachments or [],
        embeds=embeds or [],
        stickers=[],
        poll=None,
        reference=reference,
    )


class _FakeChannel:
    def __init__(self, messages=None, *, pins=None, name="general", can_read=True):
        # Discord returns newest -> oldest from channel.history().
        self._messages = list(messages or [])
        self._pins = list(pins or [])
        self.name = name
        self.last_history_kwargs = None
        perms = SimpleNamespace(read_message_history=can_read, view_channel=can_read)
        self.guild = SimpleNamespace(me=SimpleNamespace(id=999))
        self._perms = perms

    def permissions_for(self, member):
        return self._perms

    def history(self, *, limit=25, before=None):
        self.last_history_kwargs = {"limit": limit, "before": before}

        async def _gen():
            count = 0
            for m in self._messages:
                if before is not None and m.id >= before.id:
                    continue
                yield m
                count += 1
                if count >= limit:
                    break

        return _gen()

    async def pins(self):
        return list(self._pins)


@pytest.mark.asyncio
async def test_read_channel_chronological_and_excludes_status():
    t0 = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    msgs = [
        _make_msg(
            300,
            "thinking...",
            author=_make_author(999, "urch", bot=True),
            created_at=t0 + timedelta(minutes=2),
        ),
        _make_msg(
            200,
            "second message",
            author=_make_author(2, "bob", "Bob"),
            created_at=t0 + timedelta(minutes=1),
        ),
        _make_msg(100, "first message", author=_make_author(1, "alice", "Alice"), created_at=t0),
    ]
    ch = _FakeChannel(msgs, name="dev-chat")

    out = await read_channel_history(ch, limit=10, exclude_message_ids=[300])

    assert "#dev-chat — 2 message(s)" in out
    assert "thinking..." not in out
    assert out.index("first message") < out.index("second message")
    assert "oldest id:100 -> newest id:200" in out


@pytest.mark.asyncio
async def test_read_channel_query_matches_content_embed_and_attachment():
    emb = SimpleNamespace(title="Deploy Report", description="All green", fields=[])
    att = SimpleNamespace(filename="crash_trace.log")
    msgs = [
        _make_msg(3, "unrelated chatter"),
        _make_msg(2, "", embeds=[emb]),
        _make_msg(1, "here is the file", attachments=[att]),
    ]
    ch = _FakeChannel(msgs)

    out_embed = await read_channel_history(ch, query="deploy")
    assert "Deploy Report" in out_embed
    assert "unrelated chatter" not in out_embed
    assert ch.last_history_kwargs["limit"] == FILTER_SCAN_LIMIT

    out_att = await read_channel_history(ch, query="crash_trace")
    assert "[attachments: crash_trace.log]" in out_att


@pytest.mark.asyncio
async def test_read_channel_author_filter_by_name_and_mention():
    alice = _make_author(111, "alice_dev", "Alice")
    bob = _make_author(222, "bobby", "Bob")
    msgs = [
        _make_msg(2, "from bob", author=bob),
        _make_msg(1, "from alice", author=alice),
    ]
    ch = _FakeChannel(msgs)

    out_name = await read_channel_history(ch, author="@Alice")
    assert "from alice" in out_name
    assert "from bob" not in out_name

    out_id = await read_channel_history(ch, author="<@!222>")
    assert "from bob" in out_id
    assert "from alice" not in out_id


@pytest.mark.asyncio
async def test_read_channel_pins_and_before_id_pagination():
    msgs = [_make_msg(i, f"msg {i}") for i in range(10, 0, -1)]
    pins = [_make_msg(50, "Server rules: be nice"), _make_msg(51, "FAQ link")]
    ch = _FakeChannel(msgs, pins=pins)

    pin_out = await read_channel_history(ch, pins=True, query="rules")
    assert "pinned message(s)" in pin_out
    assert "Server rules: be nice" in pin_out
    assert "FAQ link" not in pin_out

    page_out = await read_channel_history(ch, limit=3, before_id="5")
    assert "msg 2" in page_out and "msg 4" in page_out
    assert "msg 5" not in page_out
    assert ch.last_history_kwargs["before"].id == 5

    bad_cursor = await read_channel_history(ch, before_id="not-a-snowflake")
    assert bad_cursor.startswith("Error: Invalid before_id")


@pytest.mark.asyncio
async def test_read_channel_permission_and_missing_channel_errors():
    assert "unavailable" in (await read_channel_history(None)).lower()

    denied = _FakeChannel([], can_read=False)
    assert "missing permission" in (await read_channel_history(denied)).lower()

    forbidden_ch = _FakeChannel([])
    resp = MagicMock(status=403, reason="Forbidden")
    forbidden_ch.history = MagicMock(side_effect=discord.Forbidden(resp, "nope"))
    assert "permission denied" in (await read_channel_history(forbidden_ch)).lower()


@pytest.mark.asyncio
async def test_read_channel_limit_clamp_and_output_budget():
    msgs = [_make_msg(i, f"entry {i} " + ("x" * 380)) for i in range(60, 0, -1)]
    ch = _FakeChannel(msgs)

    out = await read_channel_history(ch, limit=999)
    assert ch.last_history_kwargs["limit"] == MAX_LIMIT
    assert len(out) <= MAX_OUTPUT_CHARS
    assert "omitted for length" in out


@pytest.mark.asyncio
async def test_dispatcher_routes_read_channel():
    ch = _FakeChannel([_make_msg(42, "hello from channel")])
    result_text, file_obj = await dispatch_tool_call(
        "read_channel",
        '{"limit": 5, "summary": "Checking channel"}',
        {"channel": ch, "status_message_id": None},
    )
    assert file_obj is None
    assert "hello from channel" in result_text


def test_read_channel_wired_in_agent_schema_and_settings():
    assert "read_channel" in READ_ONLY_TOOLS
    assert "read_channel" in UNTRUSTED_OUTPUT_TOOLS
    assert "read_channel" in TAINT_SOURCE_TOOLS
    assert "read_channel" in _TOOL_META

    schema_names = {t["function"]["name"] for t in AGENT_TOOLS}
    assert "read_channel" in schema_names

    settings_keys = {k for k, _, _ in AVAILABLE_TOOLS}
    assert "read_channel" in settings_keys

    assert "pinned" in _summarize_tool_call("read_channel", {"pins": True}).lower()
    assert "deploy" in _summarize_tool_call("read_channel", {"query": "deploy"})
    assert "alice" in _summarize_tool_call("read_channel", {"author": "alice"})
