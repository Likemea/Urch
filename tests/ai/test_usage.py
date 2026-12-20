# tests/ai/test_usage.py
"""Tests for centralized AI usage estimation and SQLite budget telemetry aggregation."""

import time

import pytest

from systems.ai.usage import estimate_cost_usd
from systems.core.database import Database


def test_estimate_cost_usd_covers_free_quest_text_image_and_audio():
    # Truly FREE model costs $0
    cost_free, tier_free = estimate_cost_usd(
        "respan/span-01-lite", prompt_tokens=10000, modality="decision"
    )
    assert cost_free == 0.0
    assert tier_free == "free"

    # External Groq/Google model does not spend Quest Pollen
    cost_ext, tier_ext = estimate_cost_usd(
        "openai/gpt-oss-20b", prompt_tokens=1000, completion_tokens=500, modality="text"
    )
    assert cost_ext == 0.0
    assert tier_ext == "external"

    # Quest text model with cached tokens discount (openai/gpt-6-luna: $0.075/M in, $0.0075/M cached, $0.375/M out)
    cost_txt, tier_txt = estimate_cost_usd(
        "openai/gpt-6-luna",
        prompt_tokens=1_000_000,
        cached_tokens=500_000,
        completion_tokens=1_000_000,
        modality="text",
    )
    expected = 500_000 * 0.000000075 + 500_000 * 0.0000000075 + 1_000_000 * 0.000000375
    assert tier_txt == "quest"
    assert abs(cost_txt - expected) < 1e-6

    # Quest flat-rate image ($0.004)
    cost_img, tier_img = estimate_cost_usd("tongyi-mai/z-image-turbo", units=1.0, modality="image")
    assert tier_img == "quest"
    assert abs(cost_img - 0.004) < 1e-6

    # Quest TTS ($0.015 / 1K chars -> 500 chars = $0.0075)
    cost_tts, tier_tts = estimate_cost_usd("openai/tts-1", units=500.0, modality="tts")
    assert tier_tts == "quest"
    assert abs(cost_tts - 0.0075) < 1e-6


@pytest.mark.asyncio
async def test_database_ai_usage_metrics_persistence_and_summary(tmp_path):
    test_db = Database(db_path=str(tmp_path / "usage_test.db"))
    await test_db.initialize()
    try:
        now = time.time()
        await test_db.record_ai_usage(
            timestamp=now,
            feature="router",
            provider="pollinations",
            model_id="respan/span-01-lite",
            access_tier="free",
            user_id="u1",
            prompt_tokens=200,
            completion_tokens=0,
            units=0.0,
            estimated_cost_usd=0.0,
            latency_ms=85.0,
            status="ok",
        )
        await test_db.record_ai_usage(
            timestamp=now + 1.0,
            feature="chat",
            provider="pollinations",
            model_id="openai/gpt-6-luna",
            access_tier="quest",
            user_id="u1",
            prompt_tokens=1000,
            completion_tokens=400,
            units=0.0,
            estimated_cost_usd=0.000225,
            latency_ms=420.0,
            status="ok",
        )
        await test_db.record_ai_usage(
            timestamp=now + 2.0,
            feature="txt2img",
            provider="pollinations",
            model_id="tongyi-mai/z-image-turbo",
            access_tier="quest",
            user_id="u2",
            prompt_tokens=0,
            completion_tokens=0,
            units=1.0,
            estimated_cost_usd=0.004,
            latency_ms=1500.0,
            status="fallback",
            error_code="HTTP_503",
        )

        summary = await test_db.get_ai_usage_summary(hours=24)
        assert summary["total_requests"] == 3
        assert summary["free_requests"] == 1
        assert summary["quest_requests"] == 2
        assert summary["fallback_requests"] == 1
        assert summary["prompt_tokens"] == 1200
        assert summary["completion_tokens"] == 400
        assert abs(summary["estimated_cost_usd"] - 0.004225) < 1e-6
        assert summary["peak_rpm"] == 3
        assert summary["top_models"][0]["model_id"] == "tongyi-mai/z-image-turbo"
        assert summary["top_features"][0]["feature"] == "txt2img"
    finally:
        await test_db.close()
