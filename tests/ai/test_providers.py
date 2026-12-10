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


def test_vertex_models_registered_and_non_routable():
    """Verify Gemini 2.5 Flash/Pro are registered under vertex with pricing and routable=False."""
    from systems.ai.providers import _build_vertex_url
    from systems.ai.usage import estimate_cost_usd

    assert (
        _build_vertex_url("buoyant-sum-483511-p7", "global")
        == "https://aiplatform.googleapis.com/v1/projects/buoyant-sum-483511-p7/locations/global/endpoints/openapi/chat/completions"
    )
    assert (
        _build_vertex_url("buoyant-sum-483511-p7", "us-central1")
        == "https://us-central1-aiplatform.googleapis.com/v1/projects/buoyant-sum-483511-p7/locations/us-central1/endpoints/openapi/chat/completions"
    )

    for key, expected_id in (
        ("gemini-3.5-flash", "google/gemini-3.5-flash"),
        ("gemini-3.1-pro", "google/gemini-3.1-pro-preview"),
    ):
        entry = MODELS[key]
        assert entry["id"] == expected_id
        assert entry["provider"] == "vertex"
        assert entry["access_tier"] == "vertex"
        assert entry["routable"] is False
        assert entry["vision"] is True
        assert entry["tools"] is True

    # 1M prompt + 1M completion on Gemini 3.5 Flash = $0.50 + $3.00 = $3.50
    cost, tier = estimate_cost_usd(
        "google/gemini-3.5-flash",
        prompt_tokens=1_000_000,
        completion_tokens=1_000_000,
    )
    assert tier == "vertex"
    assert cost == pytest.approx(3.50, abs=1e-6)


@pytest.mark.asyncio
async def test_vertex_monthly_cap_triggers_free_fallback(fresh_db):
    """When UTC monthly Vertex spend reaches $5.00, Vertex calls fall back to a free model."""
    from datetime import UTC, datetime

    from systems.ai.catalog import catalog
    from systems.ai.usage import usage_tracker

    now_ts = datetime.now(UTC).timestamp()
    await fresh_db.record_ai_usage(
        timestamp=now_ts,
        feature="chat",
        provider="vertex",
        model_id="google/gemini-3.5-flash",
        access_tier="vertex",
        user_id="123",
        prompt_tokens=100_000,
        completion_tokens=2_000_000,
        units=0.0,
        estimated_cost_usd=5.03,
        latency_ms=420.0,
        status="ok",
        error_code=None,
    )

    status = await usage_tracker.get_vertex_monthly_status()
    assert status["capped"] is True
    assert status["spend_usd"] == pytest.approx(5.03, abs=1e-6)
    assert status["remaining_usd"] == 0.0

    # Fallback chain with allow_vertex=False must never include vertex models.
    fb_no_vertex = catalog.get_fallback_chain(allow_vertex=False)
    assert all(MODELS[k]["provider"] != "vertex" for k in fb_no_vertex)

    called_providers = []

    async def fake_post(provider_key, payload, timeout=90.0, extra_headers=None, url_override=None):
        called_providers.append((provider_key, payload["model"]))
        return {
            "choices": [{"message": {"content": "free fallback reply"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }

    with patch("systems.ai.providers._post", new=fake_post):
        resp, used_id = await call_provider(
            "gemini-3.5-flash",
            {"messages": [{"role": "user", "content": "hello"}]},
        )

    assert resp["choices"][0]["message"]["content"] == "free fallback reply"
    assert len(called_providers) == 1
    assert called_providers[0][0] != "vertex"
    assert used_id != "google/gemini-3.5-flash"


@pytest.mark.asyncio
async def test_vertex_post_uses_adc_bearer_token():
    """Verify _post('vertex', ...) fetches ADC bearer token and sends Authorization header."""
    from systems.ai.providers import _post

    captured_headers = {}

    class _FakeResp:
        status = 200
        headers = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def raise_for_status(self):
            return None

        async def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    class _FakeSession:
        def post(self, url, headers=None, json=None, timeout=None):
            captured_headers["url"] = url
            captured_headers["headers"] = dict(headers or {})
            return _FakeResp()

    with (
        patch(
            "systems.ai.providers._get_vertex_access_token", AsyncMock(return_value="adc-tok-123")
        ),
        patch("systems.ai.providers.get_session", AsyncMock(return_value=_FakeSession())),
    ):
        resp = await _post("vertex", {"model": "google/gemini-3.5-flash", "messages": []})

    assert resp["choices"][0]["message"]["content"] == "ok"
    assert captured_headers["headers"]["Authorization"] == "Bearer adc-tok-123"
    assert "/endpoints/openapi/chat/completions" in captured_headers["url"]


@pytest.mark.asyncio
async def test_vertex_anthropic_raw_predict_adapter_and_shared_cap(fresh_db):
    """Verify Claude 4.5 registration, OpenAI<->Anthropic translation, and shared $5 cap."""
    from datetime import UTC, datetime

    from systems.ai.providers import _post
    from systems.ai.usage import usage_tracker

    for key, expected_id, expected_provider in (
        ("gemini-3-flash", "google/gemini-3-flash-preview", "vertex"),
        ("glm-5.2", "zai-org/glm-5.2-maas", "vertex"),
    ):
        assert MODELS[key]["id"] == expected_id
        assert MODELS[key]["provider"] == expected_provider
        assert MODELS[key]["access_tier"] == "vertex"
        assert MODELS[key]["routable"] is False

    captured = {}

    class _FakeAnthResp:
        status = 200
        headers = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def raise_for_status(self):
            return None

        async def json(self):
            return {
                "id": "msg_123",
                "stop_reason": "tool_use",
                "content": [
                    {"type": "text", "text": "Checking weather."},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "web_search",
                        "input": {"query": "tokyo weather"},
                    },
                ],
                "usage": {
                    "input_tokens": 100,
                    "cache_read_input_tokens": 50,
                    "output_tokens": 40,
                },
            }

    class _FakeSession:
        def post(self, url, headers=None, json=None, timeout=None):
            captured["url"] = url
            captured["headers"] = dict(headers or {})
            captured["body"] = json
            return _FakeAnthResp()

    openai_payload = {
        "model": "claude-sonnet-4-5@20250929",
        "messages": [
            {"role": "system", "content": "Be concise."},
            {"role": "user", "content": "Weather in Tokyo?"},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "web_search",
                    "description": "Search web",
                    "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
                },
            }
        ],
        "max_completion_tokens": 2048,
    }

    with (
        patch(
            "systems.ai.providers._get_vertex_access_token",
            AsyncMock(return_value="adc-anth-tok"),
        ),
        patch("systems.ai.providers.get_session", AsyncMock(return_value=_FakeSession())),
    ):
        resp = await _post("vertex_anthropic", openai_payload)

    assert "/publishers/anthropic/models/claude-sonnet-4-5@20250929:rawPredict" in captured["url"]
    assert captured["headers"]["Authorization"] == "Bearer adc-anth-tok"
    assert captured["body"]["anthropic_version"] == "vertex-2023-10-16"
    assert captured["body"]["system"] == "Be concise."
    assert captured["body"]["tools"][0]["name"] == "web_search"
    assert resp["choices"][0]["finish_reason"] == "tool_calls"
    assert resp["choices"][0]["message"]["content"] == "Checking weather."
    assert resp["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "web_search"
    assert resp["usage"]["prompt_tokens"] == 150
    assert resp["usage"]["prompt_tokens_details"]["cached_tokens"] == 50
    assert resp["usage"]["completion_tokens"] == 40

    # Verify spend recorded under vertex_anthropic counts toward the shared $5 Vertex cap.
    now_ts = datetime.now(UTC).timestamp()
    await fresh_db.record_ai_usage(
        timestamp=now_ts,
        feature="chat",
        provider="vertex_anthropic",
        model_id="claude-sonnet-4-5@20250929",
        access_tier="vertex",
        user_id="123",
        prompt_tokens=100_000,
        completion_tokens=400_000,
        units=0.0,
        estimated_cost_usd=5.10,
        latency_ms=500.0,
        status="ok",
        error_code=None,
    )
    status = await usage_tracker.get_vertex_monthly_status()
    assert status["capped"] is True
    assert status["spend_usd"] == pytest.approx(5.10, abs=1e-6)


@pytest.mark.asyncio
async def test_vertex_meta_responses_adapter_and_shared_cap(fresh_db):
    """Verify Meta Muse models, OpenAI<->Responses API translation, and shared $5 cap."""
    from datetime import UTC, datetime

    from systems.ai.providers import _post
    from systems.ai.usage import usage_tracker

    assert MODELS["muse-ember-1.1"]["id"] == "muse-ember-1.1"
    assert MODELS["muse-ember-1.1"]["provider"] == "vertex_meta"
    assert MODELS["muse-ember-1.1"]["access_tier"] == "vertex"
    assert MODELS["muse-ember-1.1"]["routable"] is False
    assert "muse-spark-1.3" not in MODELS
    assert "muse-wonder-1.0" not in MODELS

    captured = {}

    class _FakeMetaResp:
        status = 200
        headers = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def raise_for_status(self):
            return None

        async def json(self):
            return {
                "id": "resp_meta_1",
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "Looking that up."}],
                    },
                    {
                        "type": "function_call",
                        "call_id": "call_abc",
                        "name": "web_search",
                        "arguments": '{"query": "muse spark"}',
                    },
                ],
                "usage": {
                    "input_tokens": 120,
                    "input_tokens_details": {"cached_tokens": 20},
                    "output_tokens": 35,
                },
            }

    class _FakeSession:
        def post(self, url, headers=None, json=None, timeout=None):
            captured["url"] = url
            captured["headers"] = dict(headers or {})
            captured["body"] = json
            return _FakeMetaResp()

    openai_payload = {
        "model": "muse-ember-1.1",
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Search Muse Ember."},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "web_search",
                    "description": "Search web",
                    "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
                },
            }
        ],
        "max_completion_tokens": 1024,
        "reasoning_effort": "low",
    }

    with (
        patch(
            "systems.ai.providers._get_vertex_access_token",
            AsyncMock(return_value="adc-meta-tok"),
        ),
        patch("systems.ai.providers.get_session", AsyncMock(return_value=_FakeSession())),
    ):
        resp = await _post("vertex_meta", openai_payload)

    assert "/publishers/meta/v1/responses" in captured["url"]
    assert captured["headers"]["Authorization"] == "Bearer adc-meta-tok"
    assert captured["body"]["instructions"] == "Be brief."
    assert captured["body"]["max_output_tokens"] == 1024
    assert captured["body"]["reasoning"] == {"effort": "low"}
    assert captured["body"]["tools"][0]["name"] == "web_search"
    assert resp["choices"][0]["finish_reason"] == "tool_calls"
    assert resp["choices"][0]["message"]["content"] == "Looking that up."
    assert resp["choices"][0]["message"]["tool_calls"][0]["id"] == "call_abc"
    assert resp["usage"]["prompt_tokens"] == 120
    assert resp["usage"]["prompt_tokens_details"]["cached_tokens"] == 20
    assert resp["usage"]["completion_tokens"] == 35

    now_ts = datetime.now(UTC).timestamp()
    await fresh_db.record_ai_usage(
        timestamp=now_ts,
        feature="chat",
        provider="vertex_meta",
        model_id="muse-ember-1.1",
        access_tier="vertex",
        user_id="123",
        prompt_tokens=200_000,
        completion_tokens=1_000_000,
        units=0.0,
        estimated_cost_usd=5.20,
        latency_ms=400.0,
        status="ok",
        error_code=None,
    )
    status = await usage_tracker.get_vertex_monthly_status()
    assert status["capped"] is True
    assert status["spend_usd"] == pytest.approx(5.20, abs=1e-6)


@pytest.mark.asyncio
async def test_vertex_nano_banana_image_gen_and_edit(fresh_db):
    """Verify Nano Banana registration, image-to-image editing payload, and shared cap tracking."""
    import base64

    from systems.ai.functions.image_gen import generate_image
    from systems.ai.usage import usage_tracker

    assert "nano-banana-pro" not in IMAGE_MODELS
    for key, expected_id in (
        ("nano-banana-2-lite", "gemini-3.1-flash-lite-image"),
        ("nano-banana-2.1", "gemini-nano-banana-2.1"),
        ("nano-banana", "gemini-2.5-flash-image"),
        ("nano-banana-3", "gemini-nano-banana-3"),
        ("nano-banana-2", "gemini-3.1-flash-image"),
    ):
        assert IMAGE_MODELS[key]["id"] == expected_id
        assert IMAGE_MODELS[key]["provider"] == "vertex"
        assert IMAGE_MODELS[key]["access_tier"] == "vertex"
    assert IMAGE_MODELS["nano-banana-2"]["generation_defaults"] == {
        "imageConfig": {"imageSize": "512"},
        "thinkingConfig": {"thinkingLevel": "MINIMAL"},
    }
    assert IMAGE_MODELS["nano-banana-3"]["generation_defaults"] == {
        "imageConfig": {"imageSize": "512x512"},
        "thinkingConfig": {"thinkingLevel": "MINIMAL"},
    }

    captured = {}
    out_png = b"\x89PNG\r\n\x1a\nfake_png_bytes"
    out_b64 = base64.b64encode(out_png).decode("ascii")

    class _FakeImgResp:
        status = 200
        headers = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def json(self):
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"inlineData": {"mimeType": "image/png", "data": out_b64}}]
                        }
                    }
                ]
            }

    class _FakeSession:
        def post(self, url, headers=None, json=None, timeout=None):
            captured["url"] = url
            captured["headers"] = dict(headers or {})
            captured["body"] = json
            return _FakeImgResp()

    with (
        patch(
            "systems.ai.functions.image_gen._get_vertex_access_token",
            AsyncMock(return_value="adc-img-tok"),
        ),
        patch(
            "systems.ai.functions.image_gen._fetch_reference_image",
            AsyncMock(return_value=(b"src-img", "image/jpeg")),
        ),
        patch("systems.ai.functions.image_gen.get_session", AsyncMock(return_value=_FakeSession())),
    ):
        discord_file = await generate_image(
            prompt="Make it pixel art",
            model="nano-banana-2.1",
            image="https://cdn.discordapp.com/attachments/1/2/cat.jpg",
            aspect_ratio="16:9",
            user_id="42",
        )

    assert discord_file is not None
    assert discord_file.filename.endswith(".png")
    assert "/publishers/google/models/gemini-nano-banana-2.1:generateContent" in captured["url"]
    assert captured["body"]["generationConfig"]["imageConfig"] == {
        "imageSize": "1K",
        "aspectRatio": "16:9",
    }
    # Ensure per-call aspect_ratio does not mutate the static catalog defaults.
    assert IMAGE_MODELS["nano-banana-2.1"]["generation_defaults"]["imageConfig"] == {
        "imageSize": "1K"
    }
    assert captured["body"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    parts = captured["body"]["contents"][0]["parts"]
    assert parts[0]["inlineData"]["mimeType"] == "image/jpeg"
    assert parts[1]["text"] == "Make it pixel art"

    status = await usage_tracker.get_vertex_monthly_status()
    assert status["spend_usd"] == pytest.approx(0.034, abs=1e-6)


@pytest.mark.asyncio
async def test_reply_context_extracts_text_and_replied_image():
    """Verify _extract_reply_context reads replied-to message text and attachment/embed image."""
    from types import SimpleNamespace

    import main as main_mod

    ref_att = SimpleNamespace(
        content_type="image/png",
        filename="art.png",
        url="https://cdn.discordapp.com/attachments/1/2/art.png",
    )
    ref_msg = SimpleNamespace(
        author=SimpleNamespace(display_name="Dani", name="dani"),
        content="Check out this drawing",
        attachments=[ref_att],
        embeds=[],
    )
    msg = SimpleNamespace(
        reference=SimpleNamespace(resolved=ref_msg, message_id=999),
        channel=SimpleNamespace(),
    )

    prefix, ref_img = await main_mod._extract_reply_context(msg)
    assert ref_img == "https://cdn.discordapp.com/attachments/1/2/art.png"
    assert prefix is not None
    assert "Replying to Dani" in prefix
    assert "Check out this drawing" in prefix
    assert ref_img in prefix


@pytest.mark.asyncio
async def test_read_bounded_streams_all_chunks_without_truncation():
    """Verify _read_bounded reads every chunk from an aiohttp.StreamReader until EOF."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import aiohttp

    from systems.ai.functions.image_gen import _read_bounded

    loop = asyncio.get_running_loop()
    reader = aiohttp.StreamReader(MagicMock(), limit=2**16, loop=loop)
    reader.feed_data(b"chunk1-")
    reader.feed_data(b"chunk2-")
    reader.feed_data(b"chunk3")
    reader.feed_eof()

    resp = SimpleNamespace(content_length=None, content=reader)
    data = await _read_bounded(resp, 1024)
    assert data == b"chunk1-chunk2-chunk3"

    reader2 = aiohttp.StreamReader(MagicMock(), limit=2**16, loop=loop)
    reader2.feed_data(b"x" * 100)
    reader2.feed_data(b"y" * 100)
    reader2.feed_eof()
    resp2 = SimpleNamespace(content_length=None, content=reader2)
    assert await _read_bounded(resp2, 150) is None
