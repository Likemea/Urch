# tests/ai/test_devlog.py
from __future__ import annotations

import re

from systems.ai.devlog import (
    ai_request_context,
    current_req_id,
    current_req_source,
    is_content_debug_enabled,
    log_decision,
    log_provider_call,
    log_reply,
    log_request_start,
    log_route,
    log_safeguard,
)

_TS_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}Z \[AI req=")


def test_devlog_hides_message_content_by_default(monkeypatch, capsys):
    monkeypatch.delenv("URCH_DEBUG_CONTENT", raising=False)
    assert is_content_debug_enabled() is False

    secret_prompt = "my secret phone number is 555-0199"
    secret_reply = "acknowledging secret 555-0199"

    with ai_request_context("abc12345", user_id="42", guild_id="100", channel_id="200") as rid:
        assert rid == "abc12345"
        assert current_req_id.get() == "abc12345"
        assert current_req_source.get() == {"guild": "100", "ch": "200", "user": "42"}
        log_request_start(
            feature="chat",
            user_id="42",
            guild_id="100",
            channel_id="200",
            prompt=secret_prompt,
            has_image=True,
        )
        log_safeguard(
            phase="input",
            stage="qwen3guard",
            verdict="safe",
            policy="None",
            latency_ms=123.4,
            reasoning="PRIVATE_REASON_TEXT",
        )
        log_decision(
            decision_model="vllm-sr/d3",
            pick="gpt-6-luna",
            effort="low",
            needs_tools=True,
            confidence=0.91,
            latency_ms=456.7,
        )
        log_route(
            source="decision",
            key="gpt-6-luna",
            model_id="openai/gpt-6-luna",
            provider="pollinations",
        )
        log_provider_call(
            provider="pollinations",
            model_id="openai/gpt-6-luna",
            feature="chat",
            cost_usd=0.00042,
            latency_ms=812.0,
            status="ok",
        )
        log_reply(
            model_id="openai/gpt-6-luna",
            status="ok",
            response_text=secret_reply,
            files=1,
            tools=["web_search"],
            latency_ms=890.1,
        )

    assert current_req_id.get() is None
    assert current_req_source.get() is None
    out = capsys.readouterr().out
    lines = out.strip().splitlines()
    assert len(lines) == 6
    assert all(_TS_PREFIX_RE.match(line) for line in lines)
    assert secret_prompt not in out
    assert secret_reply not in out
    assert "PRIVATE_REASON_TEXT" not in out
    assert (
        f"[AI req=abc12345] start feature=chat guild=100 ch=200 user=42 chars={len(secret_prompt)} img=1"
        in out
    )
    assert (
        "[AI req=abc12345] guard phase=input stage=qwen3guard verdict=safe policy=None ms=123"
        in out
    )
    assert (
        "[AI req=abc12345] decision model=vllm-sr/d3 pick=gpt-6-luna effort=low tools=True conf=0.91 ms=457"
        in out
    )
    assert (
        "[AI req=abc12345] route source=decision key=gpt-6-luna model=openai/gpt-6-luna provider=pollinations"
        in out
    )
    assert (
        "[AI req=abc12345] call provider=pollinations model=openai/gpt-6-luna feature=chat guild=100 ch=200 user=42 cost=$0.000420 status=ok ms=812"
        in out
    )
    assert (
        "[AI req=abc12345] reply model=openai/gpt-6-luna status=ok out_chars=29 files=1 tools=web_search ms=890"
        in out
    )


def test_devlog_includes_sanitized_previews_when_opt_in_enabled(monkeypatch, capsys):
    monkeypatch.setenv("URCH_DEBUG_CONTENT", "1")
    assert is_content_debug_enabled() is True

    long_prompt = "line1\nline2\t" + ("x" * 200)
    with ai_request_context("deadbeef"):
        log_request_start(feature="ask", user_id="7", prompt=long_prompt)
        log_safeguard(
            phase="input",
            stage="qwen3guard",
            verdict="unsafe_input",
            policy="Jailbreak",
            latency_ms=50,
            reasoning='Flagged "prompt injection"',
        )
        log_reply(
            model_id="openai/gpt-6-luna",
            status="ok",
            response_text="hello\nworld",
            latency_ms=100,
        )

    out = capsys.readouterr().out
    assert 'prompt="line1 line2 ' in out
    assert '..."' in out
    assert "reason=\"Flagged 'prompt injection'\"" in out
    assert 'preview="hello world"' in out
    assert len(out.strip().splitlines()) == 3
