# tests/ai/test_agent.py
"""
Tests for the AI agent loop, tool filtering, disabled tool protection,
and argument parsing.
"""

from unittest.mock import AsyncMock, patch

import pytest

from systems.ai.agent import run_agent_loop


@pytest.mark.asyncio
async def test_agent_tool_loop_rejects_disabled_tools():
    """Verify run_agent_loop disallows tool calls for tools disabled in active_tools."""
    mock_response = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "function": {
                                "name": "execute_code",
                                "arguments": '{"code": "print(1)"}',
                            },
                        }
                    ],
                }
            }
        ]
    }
    finish_response = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "Done",
                    "tool_calls": None,
                }
            }
        ]
    }

    with patch(
        "systems.ai.agent.call_provider",
        AsyncMock(
            side_effect=[
                (mock_response, "openai/gpt-oss-20b"),
                (finish_response, "openai/gpt-oss-20b"),
            ]
        ),
    ):
        with patch("systems.ai.agent.dispatch_tool_call") as mock_dispatch:
            await run_agent_loop(
                "gpt-oss-20b",
                [{"role": "user", "content": "test"}],
                {"tooling": "web_search", "model": "openai/gpt-oss-20b"},
            )
            mock_dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_agent_loop_handles_dict_and_null_arguments():
    """Verify run_agent_loop does not crash when tool arguments is a dict or None."""
    mock_response = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "function": {"name": "web_search", "arguments": {"query": "test"}},
                        },
                        {
                            "id": "c2",
                            "function": {"name": "web_search", "arguments": None},
                        },
                    ],
                }
            }
        ]
    }
    finish_response = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "Finished",
                    "tool_calls": None,
                }
            }
        ]
    }

    with patch(
        "systems.ai.agent.call_provider",
        AsyncMock(
            side_effect=[
                (mock_response, "openai/gpt-oss-20b"),
                (finish_response, "openai/gpt-oss-20b"),
            ]
        ),
    ):
        with patch(
            "systems.ai.agent.dispatch_tool_call",
            AsyncMock(return_value=("tool output", [])),
        ):
            res = await run_agent_loop(
                "gpt-oss-20b",
                [{"role": "user", "content": "test"}],
                {"tooling": "True", "model": "openai/gpt-oss-20b"},
            )
            assert res.get("raw_response") == "Finished"


@pytest.mark.asyncio
async def test_agent_tool_filtering():
    """Verify agent.py runs with only user-enabled tools."""
    user_params = {"tooling": "web_search,execute_code", "reasoning": "none"}
    base_messages = [{"role": "user", "content": "test prompt"}]

    captured_payload = None

    async def mock_call_provider(key, payload):
        nonlocal captured_payload
        captured_payload = payload
        return {"choices": [{"message": {"content": "Final answer"}}]}, "qwen/qwen3.8-27b"

    with patch("systems.ai.agent.call_provider", new=mock_call_provider):
        await run_agent_loop("qwen3.8-27b", base_messages, user_params)

    assert captured_payload is not None
    tool_names = [t["function"]["name"] for t in captured_payload.get("tools", [])]
    assert set(tool_names) == {"web_search", "execute_code", "load_skill"}
    assert captured_payload.get("reasoning_effort") == "none"


@pytest.mark.asyncio
async def test_agent_tooling_disabled():
    """Verify agent.py omits tools when user sets tooling to False."""
    user_params = {"tooling": "False", "reasoning": "low"}
    base_messages = [{"role": "user", "content": "test prompt"}]

    captured_payload = None

    async def mock_call_provider(key, payload):
        nonlocal captured_payload
        captured_payload = payload
        return {"choices": [{"message": {"content": "Final answer"}}]}, "qwen/qwen3.8-27b"

    with patch("systems.ai.agent.call_provider", new=mock_call_provider):
        await run_agent_loop("qwen3.8-27b", base_messages, user_params)

    assert captured_payload is not None
    assert "tools" not in captured_payload
    assert "tool_choice" not in captured_payload
    assert captured_payload.get("reasoning_effort") == "low"


@pytest.mark.asyncio
async def test_agent_defaults_and_length_cutoff_recovery():
    """Verify 15-step/180s/16384 defaults and finish_reason=='length' recovery & truncation notices."""
    import systems.ai.agent as agent_mod

    assert agent_mod.MAX_STEPS == 15
    assert agent_mod.MAX_LOOP_SECONDS == 180.0

    # 1. Empty content with finish_reason='length' retries once without max_completion_tokens
    seen_payloads = []

    async def fake_provider_empty_length(key, payload):
        seen_payloads.append(dict(payload))
        if len(seen_payloads) == 1:
            return {
                "choices": [
                    {"finish_reason": "length", "message": {"role": "assistant", "content": ""}}
                ]
            }, "openai/gpt-oss-20b"
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "Recovered answer"},
                }
            ]
        }, "openai/gpt-oss-20b"

    with patch("systems.ai.agent.call_provider", side_effect=fake_provider_empty_length):
        res = await run_agent_loop(
            "gpt-oss-20b",
            [{"role": "user", "content": "hard math"}],
            {"tooling": "False"},
        )

    assert len(seen_payloads) == 2
    assert seen_payloads[0]["max_completion_tokens"] == 16384
    assert "max_completion_tokens" not in seen_payloads[1]
    assert res["raw_response"] == "Recovered answer"
    assert res["trace_footer"] == ""

    # 2. Partial content with finish_reason='length' appends truncation notice without retry
    partial_resp = {
        "choices": [
            {
                "finish_reason": "length",
                "message": {"role": "assistant", "content": "Halfway through"},
            }
        ]
    }
    mock_prov = AsyncMock(return_value=(partial_resp, "openai/gpt-oss-20b"))
    with patch("systems.ai.agent.call_provider", mock_prov):
        res_partial = await run_agent_loop(
            "gpt-oss-20b",
            [{"role": "user", "content": "write essay"}],
            {"tooling": "False", "max_completion_tokens": 500},
        )

    assert mock_prov.call_count == 1
    assert res_partial["raw_response"].startswith("Halfway through")
    assert "token limit reached" in res_partial["raw_response"]


@pytest.mark.asyncio
async def test_agent_hybrid_summaries_rolling_status_and_minimal_trace():
    """Verify hybrid tool summaries, 5-line rolling status cap, and minimal trace footer."""
    from unittest.mock import MagicMock

    from systems.ai.agent import (
        _format_live_status,
        _format_trace_footer,
        _summarize_tool_call,
    )

    assert (
        _summarize_tool_call("web_search", {"query": "2026 news", "summary": "Checking 2026 news"})
        == "🔎 Checking 2026 news"
    )
    assert (
        _summarize_tool_call("web_search", {"query": "python 3.14"}) == '🔎 Searching "python 3.14"'
    )
    assert (
        _summarize_tool_call("fetch_webpage", {"url": "https://docs.python.org/3/"})
        == "🌐 Reading docs.python.org"
    )
    assert (
        _summarize_tool_call(
            "mcp_utilities", {"server": "research", "action": "call", "tool": "arxiv"}
        )
        == "🧰 research/arxiv"
    )

    trail = _format_live_status(["s1", "s2", "s3", "s4", "s5"], ["active1"])
    lines = trail.splitlines()
    assert len(lines) == 5
    assert lines[0] == "✓ s2"
    assert lines[-1] == "* active1..."

    footer = _format_trace_footer({"web_search": 3, "execute_code": 1}, 4.24)
    assert footer == "-# Used 3 🔎 Search, 1 🐍 Python • 4.2s"

    # End-to-end tool loop populates trace_footer & display_response while keeping raw_response clean
    step1 = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "t1",
                            "function": {
                                "name": "web_search",
                                "arguments": '{"query": "urch", "summary": "Searching Urch docs"}',
                            },
                        },
                        {
                            "id": "t2",
                            "function": {
                                "name": "execute_code",
                                "arguments": '{"code": "print(2+2)"}',
                            },
                        },
                    ],
                },
            }
        ]
    }
    step2 = {
        "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": "Answer is 4."}}
        ]
    }

    status_msg = MagicMock()
    status_msg.edit = AsyncMock()

    with (
        patch(
            "systems.ai.agent.call_provider",
            AsyncMock(
                side_effect=[
                    (step1, "openai/gpt-oss-20b"),
                    (step2, "openai/gpt-oss-20b"),
                ]
            ),
        ),
        patch("systems.ai.agent.dispatch_tool_call", AsyncMock(return_value=("ok", None))),
    ):
        res = await run_agent_loop(
            "gpt-oss-20b",
            [{"role": "user", "content": "test"}],
            {"tooling": "Auto", "user_id": "42"},
            status_message=status_msg,
        )

    assert res["raw_response"] == "Answer is 4."
    assert res["trace_footer"].startswith("-# Used 1 🔎 Search, 1 🐍 Python • ")
    assert res["display_response"].endswith(res["trace_footer"])
    assert status_msg.edit.await_count >= 1
    first_edit_kwargs = status_msg.edit.call_args_list[0].kwargs
    assert "Searching Urch docs" in first_edit_kwargs["content"]
    assert first_edit_kwargs["view"] is not None


@pytest.mark.asyncio
async def test_agent_stop_view_permissions_and_cancellation():
    """Verify Stop button rejects other users with standard copy and cancels active loops for owner."""
    import asyncio
    from unittest.mock import MagicMock

    from systems.ai.agent import AgentStopView

    cancel_ev = asyncio.Event()
    view = AgentStopView("100", cancel_ev)
    stop_btn = view.children[0]

    # Unauthorized non-admin click rejected ephemerally with standard Urch message
    other_inter = MagicMock()
    other_inter.user.id = 999
    other_inter.user.guild_permissions.administrator = False
    other_inter.response.send_message = AsyncMock()
    await stop_btn.callback(other_inter)
    other_inter.response.send_message.assert_awaited_once_with(
        "This isn't your menu.", ephemeral=True
    )
    assert not cancel_ev.is_set()

    # Owner click sets cancel_event and disables button
    owner_inter = MagicMock()
    owner_inter.user.id = 100
    owner_inter.user.guild_permissions.administrator = False
    owner_inter.response.edit_message = AsyncMock()
    await stop_btn.callback(owner_inter)
    assert cancel_ev.is_set()
    assert stop_btn.disabled is True
    view.stop()

    # Live cancellation inside run_agent_loop halts an in-flight tool promptly
    tool_step = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "function": {"name": "execute_code", "arguments": '{"code": "x=1"}'},
                        }
                    ],
                },
            }
        ]
    }
    captured_view = None

    async def fake_edit(**kwargs):
        nonlocal captured_view
        if kwargs.get("view") is not None:
            captured_view = kwargs["view"]

    status_msg = MagicMock()
    status_msg.edit = AsyncMock(side_effect=fake_edit)

    async def slow_tool(fn_name, fn_args, ctx):
        # Trigger Stop button while tool is running
        assert captured_view is not None
        captured_view.cancel_event.set()
        await asyncio.sleep(5.0)
        return "should not finish", None

    with (
        patch(
            "systems.ai.agent.call_provider",
            AsyncMock(return_value=(tool_step, "openai/gpt-oss-20b")),
        ),
        patch("systems.ai.agent.dispatch_tool_call", side_effect=slow_tool),
    ):
        res = await run_agent_loop(
            "gpt-oss-20b",
            [{"role": "user", "content": "run forever"}],
            {"tooling": "Auto", "user_id": "100"},
            status_message=status_msg,
        )

    assert res["stopped"] is True
    assert res["raw_response"] == "⏹️ Stopped."
