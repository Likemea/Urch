# tests/ai/test_catalog.py
"""Tests for Pollinations live catalog budget filtering, alias migration, health, and tiering."""

from systems.ai.catalog import (
    ALLOWED_COMMUNITY_MODELS,
    DISCORDBENCH_SCORES,
    FALLBACK_MODEL_KEY,
    ModelCatalog,
    classify_access_tier,
    compute_rate_limit_tier,
    is_model_healthy,
    is_model_within_budget,
)


def test_budget_filter_rejects_community_paid_and_excluded_modalities():
    assert not is_model_within_budget(
        {
            "name": "community/user/free-model",
            "category": "text",
            "community": True,
            "paid_only": False,
            "pricing": {"currency": "pollen"},
        }
    )
    assert not is_model_within_budget(
        {
            "name": "openai/paid-model",
            "category": "text",
            "community": False,
            "paid_only": True,
            "pricing": {"currency": "pollen", "promptTextTokens": "0.0000001"},
        }
    )
    for cat in ("video", "3d", "realtime"):
        assert not is_model_within_budget(
            {
                "name": f"vendor/{cat}-model",
                "category": cat,
                "community": False,
                "paid_only": False,
                "pricing": {"currency": "pollen"},
            }
        )


def test_budget_filter_text_image_and_audio_ceilings():
    # Text: <= $7.50 / 1M tokens passes; superseded Sol variants and > $7.50 rejected
    assert is_model_within_budget(
        {
            "name": "openai/gpt-6-luna",
            "category": "text",
            "community": False,
            "paid_only": False,
            "pricing": {
                "currency": "pollen",
                "promptTextTokens": "0.000000075",
                "completionTextTokens": "0.000000375",
            },
        }
    )
    assert is_model_within_budget(
        {
            "name": "openai/gpt-6.2-sol",
            "category": "text",
            "community": False,
            "paid_only": False,
            "pricing": {
                "currency": "pollen",
                "promptTextTokens": "0.0000015",
                "completionTextTokens": "0.0000075",
            },
        }
    )
    assert not is_model_within_budget(
        {
            "name": "openai/gpt-6.1-sol",
            "category": "text",
            "community": False,
            "paid_only": False,
            "pricing": {
                "currency": "pollen",
                "promptTextTokens": "0.0000015",
                "completionTextTokens": "0.0000075",
            },
        }
    )
    assert not is_model_within_budget(
        {
            "name": "moonshotai/kimi-k3.1-pro",
            "category": "text",
            "community": False,
            "paid_only": False,
            "pricing": {
                "currency": "pollen",
                "promptTextTokens": "0.000001725",
                "completionTextTokens": "0.000008625",
            },
        }
    )

    # Image flat-rate: $0.005 passes, $0.03 rejected
    assert is_model_within_budget(
        {
            "name": "black-forest-labs/flux.2-klein-4b",
            "category": "image",
            "community": False,
            "paid_only": False,
            "flat_rate": True,
            "pricing": {"currency": "pollen", "completionImageTokens": "0.005"},
        }
    )
    assert not is_model_within_budget(
        {
            "name": "black-forest-labs/flux.1.1-pro",
            "category": "image",
            "community": False,
            "paid_only": False,
            "flat_rate": True,
            "pricing": {"currency": "pollen", "completionImageTokens": "0.03"},
        }
    )
    # Image non-flat per-token: 1024 * 0.0000075 = $0.00768 > $0.0055 -> rejected
    assert not is_model_within_budget(
        {
            "name": "microsoft/mai-image-2.7-flash",
            "category": "image",
            "community": False,
            "paid_only": False,
            "flat_rate": False,
            "pricing": {"currency": "pollen", "completionImageTokens": "0.0000075"},
        }
    )

    # Audio TTS ($0.015 / 1K chars <= $0.20) & STT ($0.16 / hr <= $0.50) pass; expensive rejected
    assert is_model_within_budget(
        {
            "name": "openai/tts-1",
            "category": "audio",
            "community": False,
            "paid_only": False,
            "input_modalities": ["text"],
            "output_modalities": ["audio"],
            "pricing": {"currency": "pollen", "completionAudioTokens": "0.000015"},
        }
    )
    assert is_model_within_budget(
        {
            "name": "openai/whisper-large-v3",
            "category": "audio",
            "community": False,
            "paid_only": False,
            "input_modalities": ["audio"],
            "output_modalities": ["text"],
            "pricing": {"currency": "pollen", "promptAudioSeconds": "0.00004528"},
        }
    )
    assert not is_model_within_budget(
        {
            "name": "vendor/expensive-stt",
            "category": "audio",
            "community": False,
            "paid_only": False,
            "input_modalities": ["audio"],
            "output_modalities": ["text"],
            "pricing": {"currency": "pollen", "promptAudioSeconds": "0.001"},
        }
    )


def test_access_tier_and_rate_limit_tier_classification():
    assert classify_access_tier({"paid_only": False, "pricing": {"currency": "pollen"}}) == "free"
    assert (
        classify_access_tier(
            {"paid_only": False, "pricing": {"currency": "pollen", "promptTextTokens": "0.0000001"}}
        )
        == "quest"
    )
    assert classify_access_tier({"paid_only": True, "pricing": {}}) == "paid"

    assert compute_rate_limit_tier({"provider": "pollinations", "access_tier": "free"}) == "light"
    assert (
        compute_rate_limit_tier(
            {
                "provider": "pollinations",
                "access_tier": "quest",
                "pricing": {"completionTextTokens": "0.000000375"},
            }
        )
        == "light"
    )
    assert (
        compute_rate_limit_tier(
            {
                "provider": "pollinations",
                "access_tier": "quest",
                "pricing": {"completionTextTokens": "0.000001875"},
            }
        )
        == "medium"
    )
    assert (
        compute_rate_limit_tier(
            {
                "provider": "pollinations",
                "access_tier": "quest",
                "pricing": {"completionTextTokens": "0.00000375"},
            }
        )
        == "heavy"
    )


def test_catalog_in_place_refresh_legacy_resolution_and_health():
    cat = ModelCatalog()
    models_ref = cat.models
    images_ref = cat.image_models

    # Shorthand aliases and unknown keys resolve cleanly
    assert cat.resolve_text_key("unknown-old-model") is None
    assert cat.resolve_text_key(FALLBACK_MODEL_KEY) == FALLBACK_MODEL_KEY
    assert cat.resolve_text_key("openai") == "gpt-5.4-nano"
    assert cat.resolve_text_key("grok") == "grok-4.3"
    assert cat.resolve_text_key("openai/gpt-6-luna") == "gpt-6-luna"
    assert cat.resolve_image_entry("zimage")["id"] == "tongyi-mai/z-image-turbo"
    assert cat.resolve_image_entry(None)["id"] == "openmoss/moss-image"
    assert cat.resolve_image_entry("moss-image")["id"] == "openmoss/moss-image"
    assert cat.resolve_image_entry("moss")["id"] == "openmoss/moss-image"

    # Health check skips down / low-success routes
    assert not is_model_healthy({"health": {"status": "down", "success_rate": 0, "requests": 50}})
    assert not is_model_healthy(
        {"health": {"status": "degraded", "success_rate": 70.0, "requests": 20}}
    )
    assert is_model_healthy(
        {"health": {"status": "healthy", "success_rate": 99.0, "requests": 100}}
    )

    # Decision candidates prioritize FREE models ahead of QUEST
    dec_candidates = cat.get_decision_candidates()
    assert dec_candidates[0]["access_tier"] == "free"

    # In-place mutation preserves dict object identity
    cat.apply_raw_pollinations(
        [
            {
                "name": "tencent/hy4-flash",
                "aliases": ["hy4-flash"],
                "category": "text",
                "publisher": "Tencent",
                "community": False,
                "paid_only": False,
                "is_specialized": False,
                "title": "Hy4 Flash",
                "description": "Fast official text model.",
                "input_modalities": ["text", "image"],
                "output_modalities": ["text"],
                "tools": True,
                "reasoning": True,
                "supported_parameters": ["max_completion_tokens", "tools", "reasoning_effort"],
                "pricing": {
                    "currency": "pollen",
                    "promptTextTokens": "0.00000007",
                    "completionTextTokens": "0.000000281",
                },
                "health": {"status": "healthy", "success_rate": 98.1, "requests": 500},
            }
        ],
        is_live=True,
    )
    assert cat.models is models_ref
    assert cat.image_models is images_ref
    assert "hy4-flash" in cat.models
    assert cat.last_sync_ok is True


def test_allowlisted_community_models_pass_budget_and_seed_into_catalog():
    assert is_model_within_budget(
        {
            "name": "community/YoannDev90/qwen3.7-flash",
            "category": "text",
            "community": True,
            "paid_only": False,
            "pricing": {
                "currency": "pollen",
                "promptTextTokens": "0.0000001",
                "completionTextTokens": "0.0000004",
            },
        }
    )
    # Allowlisted community models still obey paid_only and cost ceilings
    assert not is_model_within_budget(
        {
            "name": "community/YoannDev90/qwen3.7-flash",
            "category": "text",
            "community": True,
            "paid_only": True,
            "pricing": {
                "currency": "pollen",
                "promptTextTokens": "0.0000001",
                "completionTextTokens": "0.0000004",
            },
        }
    )
    assert not is_model_within_budget(
        {
            "name": "community/Saauf/laguna-xs-2.1",
            "category": "text",
            "community": True,
            "paid_only": False,
            "pricing": {
                "currency": "pollen",
                "promptTextTokens": "0.0000004",
                "completionTextTokens": "0.000009",
            },
        }
    )

    cat = ModelCatalog()
    expected = {
        "qwen3.7-flash": "community/YoannDev90/qwen3.7-flash",
        "laguna-xs-2.1": "community/Saauf/laguna-xs-2.1",
    }
    assert set(expected.values()) == ALLOWED_COMMUNITY_MODELS
    for short_key, canonical_id in expected.items():
        assert short_key in cat.models
        assert cat.models[short_key]["id"] == canonical_id
        assert cat.models[short_key]["access_tier"] == "quest"
        assert cat.resolve_text_key(canonical_id) == short_key


def test_text_models_ordered_by_discordbench_rank_and_settings_badge():
    from systems.bot.commands.settings import ModelSelect

    cat = ModelCatalog()
    keys = list(cat.models.keys())
    ranked_keys = [k for k in keys if k in DISCORDBENCH_SCORES]
    unranked_keys = [k for k in keys if k not in DISCORDBENCH_SCORES]

    assert ranked_keys
    assert unranked_keys
    # Ranked models precede all unranked models and strictly follow DiscordBench order.
    assert keys[: len(ranked_keys)] == ranked_keys
    expected_ranked = [k for k in DISCORDBENCH_SCORES if k in cat.models]
    assert ranked_keys == expected_ranked
    assert cat.models[ranked_keys[0]]["discordbench_score"] == DISCORDBENCH_SCORES[ranked_keys[0]]
    assert "discordbench_score" not in cat.models[unranked_keys[0]]

    select = ModelSelect(user_id="1", current_model="Auto", page=0)
    top_option = select.options[1]
    assert top_option.value == ranked_keys[0]
    assert f"DB {DISCORDBENCH_SCORES[ranked_keys[0]]:.1f}" in (top_option.description or "")


def test_paid_pollinations_key_gates_allowlisted_text_models_only(monkeypatch):
    haiku_raw = {
        "name": "anthropic/claude-haiku-5.5",
        "category": "text",
        "community": False,
        "paid_only": True,
        "tools": True,
        "reasoning": True,
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.000000075",
            "completionTextTokens": "0.000000375",
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 100},
    }
    paid_image_raw = {
        "name": "black-forest-labs/flux-3-1-image",
        "category": "image",
        "community": False,
        "paid_only": True,
        "pricing": {"currency": "pollen", "completionImageTokens": "0.005"},
    }
    unlisted_paid_text = {
        "name": "openai/gpt-6.3-astra",
        "category": "text",
        "community": False,
        "paid_only": True,
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000001",
            "completionTextTokens": "0.0000005",
        },
    }

    monkeypatch.delenv("POLLINATIONS_PAID_API_KEY", raising=False)
    assert not is_model_within_budget(haiku_raw)

    monkeypatch.setenv("POLLINATIONS_PAID_API_KEY", "sk_paid_test")
    assert is_model_within_budget(haiku_raw)
    assert not is_model_within_budget(paid_image_raw)
    assert not is_model_within_budget(unlisted_paid_text)
    over_cap_paid = {
        **haiku_raw,
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000005",
            "completionTextTokens": "0.0000010",
        },
    }
    assert not is_model_within_budget(over_cap_paid)

    cat = ModelCatalog()
    cat.apply_raw_pollinations([haiku_raw, paid_image_raw, unlisted_paid_text], is_live=True)
    assert "claude-haiku-5.5" in cat.models
    assert cat.models["claude-haiku-5.5"]["provider"] == "pollinations_paid"
    assert cat.models["claude-haiku-5.5"]["access_tier"] == "paid"
    assert cat.models[FALLBACK_MODEL_KEY]["provider"] == "pollinations"
    assert "claude-haiku-5.5" not in cat.get_fallback_chain()
    assert "flux-3-1-image" not in cat.image_models
