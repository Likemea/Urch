# tests/bot/test_settings_revamp.py
"""Tests for /settings hub, Image/Audio settings views, DB persistence, and media default wiring."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from systems.ai.functions.dispatcher import dispatch_tool_call
from systems.ai.functions.image_gen import VALID_NANO_BANANA_ASPECT_RATIOS, aspect_ratio_to_dims
from systems.bot.commands.settings import (
    AudioSettingsView,
    ImageSettingsView,
    MainSettingsView,
    build_settings_summary_embed,
)
from systems.core.database import db
from systems.game.utils import get_user_ai_params, set_user_ai_param


def _make_interaction(user_id: int = 777):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        response=SimpleNamespace(
            is_done=lambda: False,
            send_message=AsyncMock(),
            edit_message=AsyncMock(),
        ),
        edit_original_response=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_settings_hub_and_grouped_summary_embed():
    view = MainSettingsView("777", bot=None)
    labels = [c.label for c in view.children]
    assert labels == ["Text", "Image", "Audio", "Personas"]

    params = {
        "model": "Auto",
        "reasoning": "low",
        "tooling": "Auto",
        "temperature": 0.8,
        "max_completion_tokens": 8192,
        "image_model": "flux",
        "image_aspect_ratio": "16:9",
        "tts_model": "openai/tts-1-hd",
        "tts_voice": "onyx",
        "stt_model": "openai/gpt-transcribe",
        "active_persona": "Default",
    }
    embed = build_settings_summary_embed(params)
    field_names = [f.name for f in embed.fields]
    assert field_names == ["💬 Text", "🎨 Image", "🔊 Audio", "🎭 Persona"]
    assert "16:9" in embed.fields[1].value
    assert "Onyx" in embed.fields[2].value
    view.stop()


@pytest.mark.asyncio
async def test_image_and_audio_settings_persist_to_db():
    uid = f"settings_revamp_{uuid.uuid4().hex[:8]}"
    try:
        params = await get_user_ai_params(uid)
        assert params["image_model"] == "Auto"
        assert params["image_aspect_ratio"] == "Auto"
        assert params["tts_model"] == "Auto"
        assert params["tts_voice"] == "Auto"
        assert params["stt_model"] == "Auto"

        img_view = ImageSettingsView(uid, params, bot=None, main_view=None)
        img_view.children[0]._values = ["flux"]
        await img_view.children[0].callback(_make_interaction(user_id=1))
        img_view.children[1]._values = ["16:9"]
        await img_view.children[1].callback(_make_interaction(user_id=1))

        audio_view = AudioSettingsView(uid, params, bot=None, main_view=None)
        audio_view.children[0]._values = ["openai/tts-1-hd"]
        await audio_view.children[0].callback(_make_interaction(user_id=1))
        audio_view.children[1]._values = ["onyx"]
        await audio_view.children[1].callback(_make_interaction(user_id=1))
        audio_view.children[2]._values = ["openai/gpt-transcribe"]
        await audio_view.children[2].callback(_make_interaction(user_id=1))

        updated = await get_user_ai_params(uid)
        assert updated["image_model"] == "flux"
        assert updated["image_aspect_ratio"] == "16:9"
        assert updated["tts_model"] == "openai/tts-1-hd"
        assert updated["tts_voice"] == "onyx"
        assert updated["stt_model"] == "openai/gpt-transcribe"
        img_view.stop()
        audio_view.stop()
    finally:
        if db.conn is not None:
            async with db._lock:
                await db.conn.execute("DELETE FROM user_params WHERE user_id = ?", (uid,))
                await db.conn.commit()


def test_aspect_ratio_to_dims_covers_all_valid_ratios():
    assert aspect_ratio_to_dims("Auto") is None
    assert aspect_ratio_to_dims(None) is None
    for ratio in VALID_NANO_BANANA_ASPECT_RATIOS:
        dims = aspect_ratio_to_dims(ratio)
        assert dims is not None
        w, h = dims
        assert 128 <= w <= 1024
        assert 128 <= h <= 1024


@pytest.mark.asyncio
async def test_dispatcher_generate_media_uses_saved_user_defaults():
    uid = f"settings_revamp_{uuid.uuid4().hex[:8]}"
    try:
        await set_user_ai_param(uid, "image_model", "flux")
        await set_user_ai_param(uid, "image_aspect_ratio", "16:9")
        await set_user_ai_param(uid, "tts_model", "openai/tts-1-hd")
        await set_user_ai_param(uid, "tts_voice", "onyx")

        fake_file = SimpleNamespace(filename="out.png")
        context = {
            "user_id": uid,
            "bot": SimpleNamespace(check_safeguard=AsyncMock(return_value={"verdict": "safe"})),
        }

        with patch(
            "systems.ai.functions.dispatcher.generate_image", new=AsyncMock(return_value=fake_file)
        ) as mock_img:
            out, f = await dispatch_tool_call(
                "generate_media",
                json.dumps({"media_type": "image", "prompt": "a glowing reef"}),
                context,
            )
            assert f is fake_file
            assert "flux" in out
            kwargs = mock_img.call_args.kwargs
            assert kwargs["model"] == "flux"
            assert kwargs["aspect_ratio"] == "16:9"
            assert kwargs["width"] == 1024
            assert kwargs["height"] == 576

        # When editing with image_url, non-edit pinned model safely falls back to nano-banana-2.1.
        with patch(
            "systems.ai.functions.dispatcher.generate_image", new=AsyncMock(return_value=fake_file)
        ) as mock_edit:
            await dispatch_tool_call(
                "generate_media",
                json.dumps(
                    {
                        "media_type": "image",
                        "prompt": "make the sky sunset",
                        "image_url": "https://example.com/a.png",
                    }
                ),
                context,
            )
            assert mock_edit.call_args.kwargs["model"] == "nano-banana-2.1"

        with patch(
            "systems.ai.functions.dispatcher.generate_audio", new=AsyncMock(return_value=fake_file)
        ) as mock_audio:
            out, f = await dispatch_tool_call(
                "generate_media",
                json.dumps({"media_type": "audio", "input": "hello world"}),
                context,
            )
            assert f is fake_file
            assert mock_audio.call_args.kwargs["model"] == "openai/tts-1-hd"
            assert mock_audio.call_args.kwargs["voice"] == "onyx"
    finally:
        if db.conn is not None:
            async with db._lock:
                await db.conn.execute("DELETE FROM user_params WHERE user_id = ?", (uid,))
                await db.conn.commit()
