# tests/ai/test_generative_ui.py
"""Unit tests for declarative Generative UI (render_ui) engine, skill, and dispatcher."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from systems.ai.functions import generative_ui as gen_ui
from systems.ai.functions.dispatcher import dispatch_tool_call
from systems.ai.functions.generative_ui import build_generative_ui
from systems.ai.skills import skill_registry


def _make_interaction(user_id: int = 111):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        message=SimpleNamespace(id=555, edit=AsyncMock()),
        response=SimpleNamespace(
            send_message=AsyncMock(),
            edit_message=AsyncMock(),
            send_modal=AsyncMock(),
            defer=AsyncMock(),
        ),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def test_generative_ui_skill_is_registered():
    skill_registry.reload()
    assert "generative-ui" in skill_registry.names()
    skill = skill_registry.get("generative-ui")
    assert skill is not None
    assert "render_ui" in skill.body


@pytest.mark.asyncio
async def test_click_counter_and_state_interpolation():
    spec = {
        "embed": {
            "title": "Clicker",
            "description": "Count: {clicks} ({unknown_key})",
            "color": "#1ABC9C",
        },
        "state": {"clicks": 0},
        "components": [
            {
                "label": "+1 ({clicks})",
                "style": "primary",
                "action": "increment",
                "key": "clicks",
                "delta": 1,
                "max": 2,
            },
            {
                "label": "Reset",
                "style": "secondary",
                "action": "set_state",
                "updates": {"clicks": 0},
            },
        ],
    }

    embed, view = build_generative_ui(spec, owner_id="111")
    assert embed.title == "Clicker"
    assert embed.description == "Count: 0 ({unknown_key})"
    assert embed.color.value == 0x1ABC9C
    assert len(view.children) == 2

    # Non-owner rejected with standard anti-slop message.
    stranger = _make_interaction(user_id=999)
    await view.children[0].callback(stranger)
    stranger.response.send_message.assert_awaited_once_with("This isn't your menu.", ephemeral=True)
    assert view.state["clicks"] == 0

    # Owner clicks +1 twice, clamped at max=2 on 3rd click.
    owner = _make_interaction(user_id=111)
    await view.children[0].callback(owner)
    assert view.state["clicks"] == 1
    edited_embed = owner.response.edit_message.call_args.kwargs["embed"]
    assert "Count: 1" in edited_embed.description

    await view.children[0].callback(_make_interaction(user_id=111))
    await view.children[0].callback(_make_interaction(user_id=111))
    assert view.state["clicks"] == 2

    # Reset button sets clicks back to 0.
    await view.children[1].callback(_make_interaction(user_id=111))
    assert view.state["clicks"] == 0
    view.stop()


@pytest.mark.asyncio
async def test_quiz_scoring_no_double_score_and_navigation():
    spec = {
        "state": {"score": 0},
        "pages": [
            {
                "id": "q1",
                "title": "Q1",
                "description": "Score: {score}",
                "components": [
                    {
                        "label": "Right",
                        "style": "success",
                        "action": "quiz",
                        "correct": True,
                        "feedback": "Nice!",
                        "next_page": "done",
                    },
                    {
                        "label": "Wrong",
                        "style": "danger",
                        "action": "quiz",
                        "correct": False,
                        "feedback": "Nope.",
                    },
                ],
            },
            {
                "id": "done",
                "title": "Finished",
                "description": "Final: {score}/1",
            },
        ],
    }

    embed, view = build_generative_ui(spec, owner_id="42")
    assert embed.footer.text == "Page 1/2"
    # Mismatched success/danger quiz button styles are flattened so answers aren't telegraphed.
    assert all(c.style == discord.ButtonStyle.secondary for c in view.children)

    right_btn = next(c for c in view.children if c.label == "Right")
    ix = _make_interaction(user_id=42)
    await right_btn.callback(ix)
    assert view.state["score"] == 1
    assert view.current_page["id"] == "done"
    ix.response.edit_message.assert_awaited_once()
    ix.followup.send.assert_awaited_once()
    assert "✅ Nice!" in ix.followup.send.call_args.args[0]

    # Going back to q1 and answering again does not double-score.
    view.current_page_idx = 0
    view.rebuild_components()
    right_btn_again = next(c for c in view.children if c.label == "Right")
    ix2 = _make_interaction(user_id=42)
    await right_btn_again.callback(ix2)
    assert view.state["score"] == 1
    view.stop()


@pytest.mark.asyncio
async def test_poll_votes_are_public_and_switchable():
    spec = {
        "embed": {"title": "Poll", "description": "Choose one"},
        "components": [
            {"label": "A", "action": "vote", "option": "Alpha"},
            {"label": "B", "action": "vote", "option": "Beta"},
        ],
    }

    embed, view = build_generative_ui(spec, owner_id="1")
    assert view.public is True
    assert any(f.name == "Votes (0)" for f in embed.fields)

    # Different user can vote and switch votes.
    await view.children[0].callback(_make_interaction(user_id=2))
    assert len(view.votes["Alpha"]) == 1
    assert len(view.votes["Beta"]) == 0

    await view.children[1].callback(_make_interaction(user_id=2))
    assert len(view.votes["Alpha"]) == 0
    assert len(view.votes["Beta"]) == 1

    # Clicking same option toggles vote off.
    await view.children[1].callback(_make_interaction(user_id=2))
    assert len(view.votes["Beta"]) == 0
    view.stop()


@pytest.mark.asyncio
async def test_select_menu_and_url_safety():
    spec = {
        "pages": [
            {"id": "home", "title": "Home", "description": "Start"},
            {"id": "about", "title": "About", "description": "Info"},
        ],
        "components": [
            {"label": "Bad Link", "action": "link", "url": "javascript:alert(1)"},
            {"label": "Good Link", "action": "link", "url": "https://example.com"},
            {
                "type": "select",
                "placeholder": "Jump to...",
                "options": [
                    {"label": "About", "value": "about", "goto": "about"},
                ],
            },
        ],
    }

    _, view = build_generative_ui(spec, owner_id="7")
    # Bad link dropped; good link + select kept in distinct rows.
    assert len(view.children) == 2
    assert isinstance(view.children[0], discord.ui.Button)
    assert view.children[0].url == "https://example.com"
    assert isinstance(view.children[1], discord.ui.Select)
    assert view.children[0].row != view.children[1].row

    select = view.children[1]
    select._values = ["about"]
    ix = _make_interaction(user_id=7)
    await select.callback(ix)
    assert view.current_page["id"] == "about"
    view.stop()


@pytest.mark.asyncio
async def test_dispatcher_render_ui_queues_payload_and_validates():
    context = {
        "user_id": "123",
        "bot": SimpleNamespace(check_safeguard=AsyncMock(return_value={"verdict": "safe"})),
    }
    payload = {
        "embed": {"title": "Hi", "description": "Hello"},
        "components": [{"label": "Ping", "action": "reply", "text": "Pong!"}],
    }
    out, view = await dispatch_tool_call("render_ui", json.dumps(payload), context)
    assert "Interactive UI queued" in out
    assert isinstance(view, gen_ui.GenerativeUIView)
    assert "ui_payload" in context
    assert context["ui_payload"]["embed"].title == "Hi"
    view.stop()

    bad_out, bad_obj = await dispatch_tool_call("render_ui", "{}", context)
    assert bad_out.startswith("Error: Invalid render_ui spec")
    assert bad_obj is None


@pytest.mark.asyncio
async def test_ask_urch_owner_only_state_handoff_and_busy_lock():
    import asyncio

    started = asyncio.Event()
    release = asyncio.Event()
    captured = {}

    async def fake_handler(*, interaction, view, prompt, in_place):
        captured["prompt"] = prompt
        captured["in_place"] = in_place
        started.set()
        await release.wait()

    spec = {
        "embed": {"title": "Dungeon", "description": "HP: {hp}"},
        "state": {"hp": 8, "gold": 5},
        "public": True,
        "components": [
            {
                "label": "Open Door",
                "style": "primary",
                "action": "ask_urch",
                "prompt": "I open the door with {hp} HP",
            }
        ],
    }

    _, view = build_generative_ui(spec, owner_id="111", callback_handler=fake_handler)
    assert "Dungeon" in view.summarize_for_history()
    assert '"hp": 8' in view.summarize_for_history()

    # Non-owner is blocked even though public=True.
    stranger = _make_interaction(user_id=999)
    await view.children[0].callback(stranger)
    stranger.response.send_message.assert_awaited_once_with("This isn't your menu.", ephemeral=True)
    assert not captured

    # Owner triggers callback; a second click while in-flight is rejected.
    owner_ix1 = _make_interaction(user_id=111)
    task = asyncio.create_task(view.children[0].callback(owner_ix1))
    await started.wait()

    owner_ix2 = _make_interaction(user_id=111)
    await view.children[0].callback(owner_ix2)
    owner_ix2.response.send_message.assert_awaited_once_with(
        "Already processing an action.", ephemeral=True
    )

    release.set()
    await task

    assert captured["in_place"] is True
    assert "I open the door with 8 HP" in captured["prompt"]
    assert '[UI state: {"hp": 8, "gold": 5}]' in captured["prompt"]
    assert view._busy is False
    view.stop()


@pytest.mark.asyncio
async def test_ask_urch_from_select_option():
    captured = {}

    async def fake_handler(*, interaction, view, prompt, in_place):
        captured["prompt"] = prompt
        captured["in_place"] = in_place

    spec = {
        "embed": {"title": "Tutor", "description": "Pick topic"},
        "components": [
            {
                "type": "select",
                "placeholder": "Topic...",
                "options": [
                    {
                        "label": "Harder Question",
                        "value": "harder",
                        "prompt": "Give me a harder question",
                        "include_state": False,
                        "in_place": False,
                    }
                ],
            }
        ],
    }

    _, view = build_generative_ui(spec, owner_id="42", callback_handler=fake_handler)
    select = view.children[0]
    select._values = ["harder"]
    await select.callback(_make_interaction(user_id=42))

    assert captured["prompt"] == "Give me a harder question"
    assert captured["in_place"] is False
    view.stop()


@pytest.mark.asyncio
async def test_modal_updates_state_chains_goto_and_reply():
    spec = {
        "state": {"hero": "Anon", "bio": ""},
        "pages": [
            {
                "id": "start",
                "title": "Character Setup",
                "description": "Hero: **{hero}**",
                "components": [
                    {
                        "label": "Edit Profile",
                        "style": "primary",
                        "modal_title": "Hero Sheet",
                        "inputs": [
                            {"key": "hero", "label": "Name", "default": "{hero}", "max_length": 20},
                            {"key": "bio", "label": "Bio", "style": "paragraph", "required": False},
                            {"key": "c3", "label": "F3"},
                            {"key": "c4", "label": "F4"},
                            {"key": "c5", "label": "F5"},
                            {"key": "c6_dropped", "label": "Dropped"},
                        ],
                        "goto": "done",
                        "reply": "Saved {hero}!",
                    },
                    {"label": "Invalid Empty Modal", "action": "modal", "inputs": []},
                ],
            },
            {
                "id": "done",
                "title": "Ready",
                "description": "Welcome, **{hero}** — {bio}",
            },
        ],
    }

    _, view = build_generative_ui(spec, owner_id="42")
    assert len(view.children) == 1  # Empty modal button dropped during normalization.

    ix = _make_interaction(user_id=42)
    await view.children[0].callback(ix)
    ix.response.send_modal.assert_awaited_once()
    modal = ix.response.send_modal.call_args.args[0]
    assert isinstance(modal, gen_ui._GenModal)
    assert modal.title == "Hero Sheet"
    assert len(modal.field_inputs) == 5
    assert modal.field_inputs[0][1].default == "Anon"
    assert modal.field_inputs[1][1].style == discord.TextStyle.paragraph

    modal.field_inputs[0][1]._value = "Lyra"
    modal.field_inputs[1][1]._value = "Arcane scout"
    submit_ix = _make_interaction(user_id=42)
    await modal.on_submit(submit_ix)

    assert view.state["hero"] == "Lyra"
    assert view.state["bio"] == "Arcane scout"
    assert view.current_page["id"] == "done"
    submit_ix.response.edit_message.assert_awaited_once()
    edited_embed = submit_ix.response.edit_message.call_args.kwargs["embed"]
    assert "Welcome, **Lyra** — Arcane scout" in edited_embed.description
    submit_ix.followup.send.assert_awaited_once()
    assert submit_ix.followup.send.call_args.args[0] == "Saved Lyra!"
    view.stop()


@pytest.mark.asyncio
async def test_modal_chaining_ask_urch_enforces_owner_and_hands_off_state():
    captured = {}

    async def fake_handler(*, interaction, view, prompt, in_place):
        captured["prompt"] = prompt
        captured["in_place"] = in_place

    spec = {
        "embed": {"title": "Wordle", "description": "Guess: {guess}"},
        "state": {"guess": "—"},
        "public": True,
        "components": [
            {
                "type": "select",
                "placeholder": "Action...",
                "options": [
                    {
                        "label": "Type Guess",
                        "value": "guess",
                        "modal": {
                            "title": "Your Guess",
                            "inputs": [{"key": "guess", "label": "Word", "max_length": 5}],
                        },
                        "prompt": "Evaluate guess {guess}",
                    }
                ],
            }
        ],
    }

    _, view = build_generative_ui(spec, owner_id="111", callback_handler=fake_handler)
    select = view.children[0]
    select._values = ["guess"]

    # Non-owner blocked before modal opens because modal chains ask_urch.
    stranger = _make_interaction(user_id=999)
    await select.callback(stranger)
    stranger.response.send_message.assert_awaited_once_with("This isn't your menu.", ephemeral=True)
    stranger.response.send_modal.assert_not_called()

    # Owner opens and submits modal -> state updated and handed off to ask_urch.
    owner_ix = _make_interaction(user_id=111)
    await select.callback(owner_ix)
    owner_ix.response.send_modal.assert_awaited_once()
    modal = owner_ix.response.send_modal.call_args.args[0]
    modal.field_inputs[0][1]._value = "CRANE"

    submit_ix = _make_interaction(user_id=111)
    await modal.on_submit(submit_ix)

    assert view.state["guess"] == "CRANE"
    assert "Evaluate guess CRANE" in captured["prompt"]
    assert '"guess": "CRANE"' in captured["prompt"]
    assert captured["in_place"] is True
    submit_ix.response.edit_message.assert_awaited_once()
    assert "Guess: CRANE" in submit_ix.response.edit_message.call_args.kwargs["embed"].description
    view.stop()


@pytest.mark.asyncio
async def test_attachment_urls_validated_against_queued_files():
    spec = {
        "pages": [
            {
                "id": "p1",
                "title": "Chart 1",
                "image": "attachment://CHART.PNG",
                "thumbnail": "attachment://../escape.png",
            },
            {
                "id": "p2",
                "title": "Chart 2",
                "image": "attachment://not_queued.png",
            },
        ]
    }
    embed, view = build_generative_ui(spec, owner_id="1", allowed_attachments={"chart.png"})
    assert embed.image.url == "attachment://chart.png"
    assert embed.thumbnail.url is None
    assert view.pages[1]["image"] is None
    view.stop()


@pytest.mark.asyncio
async def test_dispatcher_queues_deduped_files_and_binds_in_render_ui():
    import io
    from unittest.mock import AsyncMock, patch

    f1 = discord.File(io.BytesIO(b"png1"), filename="plot.png")
    f2 = discord.File(io.BytesIO(b"png2"), filename="plot.png")
    ctx: dict = {"files": [], "user_id": "42"}

    with patch(
        "systems.ai.functions.dispatcher.run_sandboxed_python",
        new=AsyncMock(return_value=("done", [f1, f2])),
    ):
        out, _ = await dispatch_tool_call("execute_code", '{"code": "pass"}', ctx)

    assert "attachment://plot.png" in out
    assert "attachment://plot_2.png" in out
    assert [f.filename for f in ctx["files"]] == ["plot.png", "plot_2.png"]

    ui_out, view = await dispatch_tool_call(
        "render_ui",
        '{"pages": [{"title": "A", "image": "attachment://plot.png"}, {"title": "B", "image": "attachment://plot_2.png"}]}',
        ctx,
    )
    assert "Interactive UI queued" in ui_out
    assert ctx["ui_payload"]["embed"].image.url == "attachment://plot.png"
    assert view.pages[1]["image"] == "attachment://plot_2.png"
    view.stop()
