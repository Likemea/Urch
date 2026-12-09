# tests/ai/test_providers.py
"""
Tests for LLM model registries, image model registries, payload sanitization,
and vision routing.
"""

from unittest.mock import AsyncMock, patch

import pytest

from systems.ai.providers import (
    FALLBACK_MODEL_KEY,
    IMAGE_MODELS,
    MODELS,
    PROVIDERS,
    ProviderClientError,
    call_provider,
    sanitize_payload,
)

REQUIRED_MODEL_FIELDS = {
    "id",
    "disp",
    "provider",
    "vision",
    "reasoning_effort",
    "tools",
    "response_format",
    "routable",
}


def test_models_have_required_fields():
    assert FALLBACK_MODEL_KEY in MODELS, "Fallback model key missing from MODELS"

    for key, entry in MODELS.items():
        missing = REQUIRED_MODEL_FIELDS - set(entry)
        assert not missing, f"MODELS['{key}'] missing fields: {missing}"


def test_models_use_known_providers():
    for key, entry in MODELS.items():
        assert entry["provider"] in PROVIDERS, (
            f"MODELS['{key}'] uses unknown provider '{entry['provider']}'"
        )


def test_routable_models_have_router_info():
    for key, entry in MODELS.items():
        if entry.get("routable"):
            assert entry.get("router_info"), f"Routable model '{key}' has no router_info"


def test_image_models_well_formed():
    for key, entry in IMAGE_MODELS.items():
        assert "id" in entry, f"IMAGE_MODELS['{key}'] missing id"
        assert "disp" in entry, f"IMAGE_MODELS['{key}'] missing disp"


def test_agent_sanitize_gpt_oss_reasoning():
    """Verify sanitize_payload pops reasoning_effort: 'none' for gpt-oss models."""
    caps = {"reasoning_effort": True}
    payload = {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "hello"}],
        "reasoning_effort": "none",
    }
    cleaned = sanitize_payload(payload, caps)
    assert "reasoning_effort" not in cleaned

    payload_low = {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "hello"}],
        "reasoning_effort": "low",
    }
    cleaned_low = sanitize_payload(payload_low, caps)
    assert cleaned_low["reasoning_effort"] == "low"


@pytest.mark.asyncio
async def test_vision_payload_sanitization_and_routing():
    """Verifies that non-vision models have multimodal content flattened, and router prompts include [Vision]."""
    import main as main_mod

    fallback_caps = MODELS[FALLBACK_MODEL_KEY]
    assert fallback_caps.get("vision") is False

    multimodal_payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Describe this image:"},
                    {"type": "image_url", "image_url": {"url": "https://example.com/cat.jpg"}},
                ],
            }
        ]
    }

    sanitized = sanitize_payload(multimodal_payload, fallback_caps)
    flattened_msg = sanitized["messages"][0]["content"]
    assert isinstance(flattened_msg, str)
    assert "Describe this image:" in flattened_msg
    assert "https://example.com/cat.jpg" in flattened_msg

    vision_caps = {"id": "test-vision-model", "vision": True}
    sanitized_vision = sanitize_payload(multimodal_payload, vision_caps)
    assert isinstance(sanitized_vision["messages"][0]["content"], list)

    with (
        patch("main.decide_route", AsyncMock(side_effect=RuntimeError("offline"))),
        patch("main.call_model_direct", AsyncMock()) as mock_direct,
    ):
        user_params = {"model": "nemotron-3.5-lightning"}
        mock_direct.return_value = {"choices": [{"message": {"content": "gemini-3.5-flash-lite"}}]}

        chosen = await main_mod.choose_model(
            "Look at this", user_params=user_params, image_url="https://example.com/pic.png"
        )
        assert chosen.get("vision") is True

        call_args = mock_direct.call_args[0]
        payload = call_args[2]
        system_content = payload["messages"][0]["content"]
        assert "[Vision]" in system_content


def test_sanitize_payload_respects_supported_parameters():
    """Strip temperature/top_p when a live Pollinations model does not advertise them."""
    caps = {
        "id": "openai/gpt-5.4-nano",
        "vision": True,
        "tools": True,
        "reasoning_effort": True,
        "response_format": True,
        "supported_parameters": ["max_completion_tokens", "stream", "tools", "reasoning_effort"],
    }
    cleaned = sanitize_payload(
        {
            "messages": [{"role": "user", "content": "hi"}],
            "temperature": 0.7,
            "top_p": 0.9,
            "max_completion_tokens": 500,
            "reasoning_effort": "low",
        },
        caps,
    )
    assert "temperature" not in cleaned
    assert "top_p" not in cleaned
    assert cleaned["max_completion_tokens"] == 500
    assert cleaned["reasoning_effort"] == "low"


@pytest.mark.asyncio
async def test_call_provider_fails_over_immediately_on_402():
    """402 budget errors should skip stripped retry and fail over directly to fallback."""
    calls = []

    async def fake_post(provider_key, payload, timeout=20, extra_headers=None, url_override=None):
        calls.append(payload["model"])
        if len(calls) == 1:
            raise ProviderClientError(402, "budget exceeded", error_code="KEY_BUDGET_EXCEEDED")
        return {
            "choices": [{"message": {"content": "recovered"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }

    with patch("systems.ai.providers._post", new=fake_post):
        resp, used_id = await call_provider(
            "gpt-5.4-mini", {"messages": [{"role": "user", "content": "hi"}]}
        )

    assert resp["choices"][0]["message"]["content"] == "recovered"
    assert len(calls) == 2
    assert calls[0] != calls[1]
    assert used_id == calls[1]


@pytest.mark.asyncio
async def test_call_provider_timeout_context_and_stage3_preserves_tools():
    """Verify 90s default timeout, ContextVar clamping, and Stage 3 tool/token preservation."""
    from systems.ai.providers import (
        DEFAULT_MAX_COMPLETION_TOKENS,
        DEFAULT_PROVIDER_TIMEOUT,
        current_request_timeout,
    )

    assert DEFAULT_PROVIDER_TIMEOUT == 90.0
    assert DEFAULT_MAX_COMPLETION_TOKENS == 16384

    captured = []

    async def fake_post(provider_key, payload, timeout=90.0, extra_headers=None, url_override=None):
        captured.append((payload["model"], timeout, dict(payload)))
        if len(captured) == 1:
            raise ProviderClientError(402, "budget exceeded", error_code="KEY_BUDGET_EXCEEDED")
        return {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 5},
        }

    tools = [{"type": "function", "function": {"name": "web_search", "parameters": {}}}]
    tok = current_request_timeout.set(42.5)
    try:
        with patch("systems.ai.providers._post", new=fake_post):
            _, used_id = await call_provider(
                "gpt-5.4-mini",
                {
                    "messages": [{"role": "user", "content": "hi"}],
                    "tools": tools,
                    "tool_choice": "auto",
                },
            )
    finally:
        current_request_timeout.reset(tok)

    assert len(captured) == 2
    assert captured[0][1] == 42.5
    fb_model, fb_timeout, fb_payload = captured[1]
    assert fb_model == used_id
    assert fb_timeout == 42.5
    assert fb_payload["tools"] == tools
    assert fb_payload["tool_choice"] == "auto"
    assert fb_payload["max_completion_tokens"] == 16384
    assert fb_payload.get("top_p", 1.0) == 1.0
