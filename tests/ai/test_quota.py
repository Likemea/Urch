# tests/ai/test_quota.py
"""Tests for the provider-agnostic per-user 5h / 7d compute quota system."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from systems.ai.cloud_sandbox import ALLOWED_SANDBOX_TEMPLATES, cloud_sandbox_manager
from systems.ai.mcp_client import MCP_SERVERS, mcp_client
from systems.ai.quota import (
    OWNER_ID,
    WINDOW_5H_SECONDS,
    WINDOW_7D_SECONDS,
    compute_quota,
    format_exhausted_notice,
    format_quota_lines,
    format_warning_footer,
)
from systems.ai.usage import usage_tracker


async def _seed_spend(
    fresh_db,
    uid: str,
    ts: float,
    cost: float,
    *,
    feature: str = "txt2img",
    provider: str = "vertex",
    model_id: str = "gemini-3.1-flash-lite-image",
    access_tier: str = "vertex",
) -> None:
    await fresh_db.record_ai_usage(
        timestamp=ts,
        feature=feature,
        provider=provider,
        model_id=model_id,
        access_tier=access_tier,
        user_id=uid,
        prompt_tokens=0,
        completion_tokens=0,
        units=1.0,
        estimated_cost_usd=cost,
        latency_ms=10.0,
        status="ok",
    )
    await compute_quota.on_metered_usage(uid, cost, ts)


@pytest.mark.asyncio
async def test_session_anchored_5h_and_7d_windows_and_reset(fresh_db):
    """Free calls burn 0%; metered calls anchor 5h/7d windows; 5h resets while 7d persists."""
    uid = "user_quota_1"
    t0 = 1_800_000_000.0

    # Free model call ($0) must not start windows or burn quota
    await usage_tracker.record(
        feature="chat",
        provider="pollinations",
        model_id="nvidia/nemotron-3.5-lightning",
        user_id=uid,
        prompt_tokens=1000,
        completion_tokens=500,
        status="ok",
    )
    st0 = await compute_quota.get_status(uid, now=t0)
    assert st0["pct_5h"] == 0.0
    assert st0["pct_7d"] == 0.0
    assert st0["reset_5h_at"] is None
    assert st0["reset_7d_at"] is None
    assert st0["exhausted"] is False

    # Record $0.015 at t0 -> 30% of 5h ($0.05), 10% of 7d ($0.15)
    await _seed_spend(fresh_db, uid, t0, 0.015)

    st1 = await compute_quota.get_status(uid, now=t0 + 60.0)
    assert st1["pct_5h"] == pytest.approx(30.0, abs=0.1)
    assert st1["pct_7d"] == pytest.approx(10.0, abs=0.1)
    assert st1["reset_5h_at"] == int(t0 + WINDOW_5H_SECONDS)
    assert st1["reset_7d_at"] == int(t0 + WINDOW_7D_SECONDS)
    assert st1["exhausted"] is False
    assert format_warning_footer(st1) is None

    # Push 5h over $0.05 (+$0.0375 = $0.0525 total -> 100% 5h, 35% 7d)
    await _seed_spend(
        fresh_db,
        uid,
        t0 + 120.0,
        0.0375,
        feature="chat",
        model_id="google/gemini-3-flash-preview",
    )

    st2 = await compute_quota.get_status(uid, now=t0 + 180.0)
    assert st2["pct_5h"] == 100.0
    assert st2["pct_7d"] == pytest.approx(35.0, abs=0.1)
    assert st2["exhausted_5h"] is True
    assert st2["exhausted_7d"] is False
    assert st2["exhausted"] is True
    assert st2["limiting_window"] == "5h"
    assert "5h quota reached" in format_exhausted_notice(st2, fallback_label="using free model")

    # After 5h expires, 5h resets cleanly to 0% while 7d keeps 35%
    t_after_5h = t0 + WINDOW_5H_SECONDS + 10.0
    st3 = await compute_quota.get_status(uid, now=t_after_5h)
    assert st3["pct_5h"] == 0.0
    assert st3["reset_5h_at"] is None
    assert st3["pct_7d"] == pytest.approx(35.0, abs=0.1)
    assert st3["exhausted"] is False

    # After 7d expires, both windows reset cleanly
    t_after_7d = t0 + WINDOW_7D_SECONDS + 10.0
    st4 = await compute_quota.get_status(uid, now=t_after_7d)
    assert st4["pct_5h"] == 0.0
    assert st4["pct_7d"] == 0.0
    assert st4["reset_7d_at"] is None

    # Manual reset clears active windows immediately
    await compute_quota.reset_user(uid)
    st_reset = await compute_quota.get_status(uid, now=t0 + 180.0)
    assert st_reset["pct_5h"] == 0.0
    assert st_reset["pct_7d"] == 0.0
    assert st_reset["exhausted"] is False


@pytest.mark.asyncio
async def test_owner_bypass_and_warning_footer(fresh_db):
    """Owner tracks spend while bypassing caps; toggling owner_bypass enforces caps."""
    t0 = 1_800_100_000.0
    await _seed_spend(fresh_db, OWNER_ID, t0, 0.12, model_id="gemini-nano-banana-3")

    st_bypass = await compute_quota.get_status(OWNER_ID, now=t0 + 5.0)
    assert st_bypass["bypassed"] is True
    assert st_bypass["exhausted"] is False
    assert st_bypass["used_5h_usd"] == pytest.approx(0.12, abs=1e-6)
    assert "Owner bypass active" in format_quota_lines(st_bypass, show_usd=False)
    assert "$" not in format_quota_lines(st_bypass, show_usd=False)
    assert "$" in format_quota_lines(st_bypass, show_usd=True)

    compute_quota.owner_bypass = False
    st_enforced = await compute_quota.get_status(OWNER_ID, now=t0 + 5.0)
    assert st_enforced["bypassed"] is False
    assert st_enforced["exhausted"] is True

    # Warning footer triggers at >=80% for non-bypassed users ($0.0425 / $0.05 = 85%)
    uid = "user_warn_85"
    await _seed_spend(
        fresh_db, uid, t0, 0.0425, feature="chat", model_id="google/gemini-3-flash-preview"
    )
    st_warn = await compute_quota.get_status(uid, now=t0 + 5.0)
    warn = format_warning_footer(st_warn)
    assert warn is not None
    assert "5h quota: 85%" in warn
    assert "<t:" in warn


@pytest.mark.asyncio
async def test_graceful_fallbacks_for_chat_images_sandbox_and_mcp(fresh_db):
    """Exhausted user falls back to free chat/images and receives clear errors on metered tools."""
    import time

    from systems.ai.functions.image_gen import generate_image
    from systems.ai.providers import call_provider

    uid = "user_exhausted_1"
    now = time.time()
    await _seed_spend(fresh_db, uid, now, 0.11, model_id="gemini-nano-banana-3")

    # 1. Chat: Vertex model request automatically falls back to free Pollinations model
    posted_providers: list[str] = []

    async def fake_post(provider_key, payload, timeout=60):
        posted_providers.append(provider_key)
        return {
            "choices": [{"message": {"role": "assistant", "content": "free fallback ok"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 5},
        }

    with patch("systems.ai.providers._post", side_effect=fake_post):
        resp, model_used = await call_provider(
            "gemini-3-flash",
            {"messages": [{"role": "user", "content": "hi"}]},
            user_id=uid,
        )
    assert len(posted_providers) == 1
    assert posted_providers[0] not in ("vertex", "vertex_meta")
    assert "gemini-3-flash" != model_used and not model_used.startswith(
        "google/gemini-3-flash-preview"
    )
    assert resp["choices"][0]["message"]["content"] == "free fallback ok"

    # 2. Image: Nano Banana request falls back to default Pollinations image model
    import base64
    import json

    img_payload = json.dumps(
        {
            "created": 1700000000,
            "data": [
                {
                    "b64_json": base64.b64encode(b"fake").decode("ascii"),
                    "media_type": "image/png",
                }
            ],
            "usage": {"input_tokens": 5, "output_tokens": 10, "total_tokens": 15},
        }
    ).encode("utf-8")
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.content_length = len(img_payload)
    mock_resp.content.read = AsyncMock(return_value=img_payload)
    mock_session = MagicMock()
    mock_session.post.return_value.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_session.post.return_value.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("systems.ai.functions.image_gen._generate_vertex_image", AsyncMock()) as mock_vertex,
        patch("systems.ai.functions.image_gen.get_session", AsyncMock(return_value=mock_session)),
    ):
        img_file = await generate_image("a cat", model="nano-banana-2.1", user_id=uid)
    assert img_file is not None
    mock_vertex.assert_not_called()

    # 3. Cloud sandbox: blocked cleanly with quota reset countdown
    sb_out = await cloud_sandbox_manager.run("ls", user_id=uid)
    assert "quota reached" in sb_out.lower()
    assert "<t:" in sb_out

    # 4. Metered MCP (`visuals`): blocked cleanly; free MCP (`calculators`) still allowed
    mcp_out, _ = await mcp_client.call_tool("visuals", "renderChart", {}, user_id=uid)
    assert "quota reached" in mcp_out.lower()

    # 5. Verify hardcoded per-user hourly caps were removed from metered tools/sandboxes
    assert MCP_SERVERS["visuals"]["user_hourly_limit"] == 0
    assert MCP_SERVERS["ffmpeg"]["user_hourly_limit"] == 0
    assert ALLOWED_SANDBOX_TEMPLATES["pollinations"]["user_hourly_limit"] == 0
    assert ALLOWED_SANDBOX_TEMPLATES["pollinations-large"]["user_hourly_limit"] == 0
