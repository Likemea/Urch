# tests/ai/test_mcp_and_sandbox.py
"""Tests for Pollinations Streamable HTTP MCP client, anti-drain quotas, and guarded cloud sandboxes."""

from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from systems.ai.cloud_sandbox import (
    ALLOWED_SANDBOX_TEMPLATES,
    MAX_SANDBOX_TIMEOUT_SECONDS,
    CloudSandboxManager,
    _is_safe_sandbox_path,
)
from systems.ai.functions.dispatcher import dispatch_tool_call
from systems.ai.mcp_client import (
    MeteredQuotaGuard,
    PollinationsMCPClient,
    _download_allowed_media,
    parse_mcp_http_payload,
)
from systems.ai.usage import estimate_cost_usd


def test_parse_mcp_http_payload_handles_sse_and_json():
    sse = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"ok"}]}}\n\n'
    )
    parsed_sse = parse_mcp_http_payload("text/event-stream; charset=utf-8", sse)
    assert parsed_sse["result"]["content"][0]["text"] == "ok"

    parsed_json = parse_mcp_http_payload(
        "application/json", '{"jsonrpc":"2.0","id":2,"result":{"tools":[]}}'
    )
    assert parsed_json["result"]["tools"] == []


def test_metered_quota_guard_enforces_cooldown_caps_and_spend_breaker():
    guard = MeteredQuotaGuard(max_hourly_spend_usd=0.10)
    t0 = 10_000.0

    ok, _ = guard.check_and_consume(
        "mcp:visuals",
        "u1",
        cooldown_s=10.0,
        user_hourly_limit=2,
        global_hourly_limit=5,
        is_metered=True,
        now=t0,
    )
    assert ok is True

    # Cooldown hit
    ok2, reason2 = guard.check_and_consume(
        "mcp:visuals",
        "u1",
        cooldown_s=10.0,
        user_hourly_limit=2,
        global_hourly_limit=5,
        is_metered=True,
        now=t0 + 2.0,
    )
    assert ok2 is False
    assert "cooldown" in reason2.lower()

    # Second call after cooldown passes
    ok3, _ = guard.check_and_consume(
        "mcp:visuals",
        "u1",
        cooldown_s=10.0,
        user_hourly_limit=2,
        global_hourly_limit=5,
        is_metered=True,
        now=t0 + 15.0,
    )
    assert ok3 is True

    # User hourly cap hit
    ok4, reason4 = guard.check_and_consume(
        "mcp:visuals",
        "u1",
        cooldown_s=10.0,
        user_hourly_limit=2,
        global_hourly_limit=5,
        is_metered=True,
        now=t0 + 30.0,
    )
    assert ok4 is False
    assert "hourly limit" in reason4.lower()

    # Global spend cap blocks metered calls for other users, but NOT free MCP calls
    guard.record_spend(0.11, now=t0 + 35.0)
    ok_metered, reason_m = guard.check_and_consume(
        "mcp:visuals",
        "u2",
        cooldown_s=10.0,
        user_hourly_limit=2,
        global_hourly_limit=5,
        is_metered=True,
        now=t0 + 40.0,
    )
    assert ok_metered is False
    assert "budget cap" in reason_m.lower()

    ok_free, _ = guard.check_and_consume(
        "mcp:calculators",
        "u2",
        cooldown_s=1.0,
        user_hourly_limit=60,
        global_hourly_limit=400,
        is_metered=False,
        now=t0 + 40.0,
    )
    assert ok_free is True


@pytest.mark.asyncio
async def test_download_allowed_media_enforces_host_allowlist_and_type():
    session = MagicMock()
    # Non-Pollinations hosts must never be fetched
    res_evil = await _download_allowed_media("https://evil.example/pic.png", session)
    assert res_evil is None
    res_local = await _download_allowed_media("http://127.0.0.1/pic.png", session)
    assert res_local is None
    session.get.assert_not_called()

    # Valid media.pollinations.ai PNG attaches as discord.File
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.content_length = 16
    mock_resp.headers = {"Content-Type": "image/png"}
    mock_resp.content.read = AsyncMock(return_value=b"\x89PNG\r\n\x1a\n12345678")
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=mock_resp)
    cm.__aexit__ = AsyncMock(return_value=None)
    session.get = MagicMock(return_value=cm)

    file_obj = await _download_allowed_media("https://media.pollinations.ai/chart.png", session)
    assert isinstance(file_obj, discord.File)
    assert file_obj.filename.endswith(".png")


@pytest.mark.asyncio
async def test_mcp_client_rejects_unlisted_servers_and_attaches_visuals():
    client = PollinationsMCPClient()

    out_bad, files_bad = await client.call_tool("composio", "send_email", {})
    assert "not allowed" in out_bad.lower()
    assert files_bad == []

    fake_rpc = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [
                {"type": "text", "text": "Rendered chart: https://media.pollinations.ai/abc123"}
            ]
        },
    }
    fake_file = MagicMock(spec=discord.File)
    with (
        patch.object(client, "_rpc", AsyncMock(return_value=fake_rpc)),
        patch(
            "systems.ai.mcp_client._download_allowed_media",
            AsyncMock(return_value=fake_file),
        ),
        patch("systems.ai.mcp_client.get_session", AsyncMock(return_value=MagicMock())),
    ):
        out, files = await client.call_tool(
            "visuals", "renderDiagram", {"source": "graph TD; A-->B"}, user_id="u1"
        )

    assert "media.pollinations.ai/abc123" in out
    assert files == [fake_file]


def test_cloud_sandbox_path_validation_and_cost_estimates():
    assert _is_safe_sandbox_path("script.py")
    assert _is_safe_sandbox_path("/home/user/app.py")
    assert _is_safe_sandbox_path("/tmp/out.txt")
    assert not _is_safe_sandbox_path("/etc/passwd")
    assert not _is_safe_sandbox_path("/home/user/../../etc/passwd")
    assert not _is_safe_sandbox_path("../secret")

    std_cost, std_tier = estimate_cost_usd(
        "sandbox/pollinations",
        units=30.0,
        modality="sandbox",
        entry={
            "id": "sandbox/pollinations",
            "access_tier": "quest",
            "pricing": {
                "runtimePerSecond": str(
                    ALLOWED_SANDBOX_TEMPLATES["pollinations"]["runtimePerSecond"]
                )
            },
        },
    )
    assert std_tier == "quest"
    assert abs(std_cost - (30.0 * 0.00000925)) < 1e-7

    vis_cost, vis_tier = estimate_cost_usd(
        "mcp/visuals/renderChart",
        units=2.0,
        modality="mcp",
        entry={
            "id": "mcp/visuals/renderChart",
            "access_tier": "quest",
            "pricing": {"runtimePerSecond": "0.000025"},
        },
    )
    assert vis_tier == "quest"
    assert abs(vis_cost - 0.00005) < 1e-8


@pytest.mark.asyncio
async def test_cloud_sandbox_enforces_template_whitelist_30s_timeout_and_always_pauses():
    mgr = CloudSandboxManager()

    # Disallowed templates rejected immediately
    res_azure = await mgr.run("echo hi", template="pollinations-azure-xl", user_id="u1")
    assert "not allowed" in res_azure.lower()

    calls: list[tuple[str, dict]] = []

    async def fake_machines(tool_name: str, arguments: dict, timeout: int = 20):
        calls.append((tool_name, dict(arguments)))
        if tool_name == "create_sandbox":
            return '{"sandboxId": "sbx_test_12345"}', False
        if tool_name == "connect_sandbox":
            return '{"status": "running"}', False
        if tool_name == "run_command":
            return "hello from cloud", False
        if tool_name == "pause_sandbox":
            return '{"status": "paused"}', False
        return "ok", False

    with (
        patch.object(mgr, "_machines_call", side_effect=fake_machines),
        patch(
            "systems.ai.cloud_sandbox.mcp_client.quota_guard.check_and_consume",
            return_value=(True, ""),
        ),
    ):
        # Request absurd 9999s timeout -> must be clamped to 30s
        out1 = await mgr.run("echo hi", template="pollinations", timeout=9999, user_id="u1")
        assert "hello from cloud" in out1

        # Second run for same user resumes paused sandbox via connect_sandbox, then pauses again
        out2 = await mgr.run("echo hi2", template="pollinations", timeout=15, user_id="u1")
        assert "hello from cloud" in out2

    create_calls = [args for name, args in calls if name == "create_sandbox"]
    connect_calls = [args for name, args in calls if name == "connect_sandbox"]
    run_calls = [args for name, args in calls if name == "run_command"]
    pause_calls = [args for name, args in calls if name == "pause_sandbox"]

    assert len(create_calls) == 1
    assert create_calls[0]["timeout"] == MAX_SANDBOX_TIMEOUT_SECONDS
    assert len(connect_calls) == 1
    assert connect_calls[0]["sandboxId"] == "sbx_test_12345"
    assert connect_calls[0]["timeout"] == 15
    assert run_calls[0]["timeoutMs"] == MAX_SANDBOX_TIMEOUT_SECONDS * 1000
    assert run_calls[1]["timeoutMs"] == 15_000
    assert len(pause_calls) == 2
    assert mgr.get_status()["active_count"] == 0


@pytest.mark.asyncio
async def test_cloud_sandbox_pauses_even_when_command_raises():
    mgr = CloudSandboxManager()
    paused: list[str] = []

    async def fake_machines(tool_name: str, arguments: dict, timeout: int = 20):
        if tool_name == "create_sandbox":
            return '{"sandboxId": "sbx_err_99999"}', False
        if tool_name == "run_command":
            raise RuntimeError("boom")
        if tool_name == "pause_sandbox":
            paused.append(arguments["sandboxId"])
            return '{"status": "paused"}', False
        return "ok", False

    with (
        patch.object(mgr, "_machines_call", side_effect=fake_machines),
        patch(
            "systems.ai.cloud_sandbox.mcp_client.quota_guard.check_and_consume",
            return_value=(True, ""),
        ),
    ):
        out = await mgr.run("exit 1", template="pollinations-large", user_id="u2")

    assert "execution error" in out.lower()
    assert paused == ["sbx_err_99999"]
    assert mgr.get_status()["active_count"] == 0


@pytest.mark.asyncio
async def test_dispatcher_enforces_mcp_groups_and_safeguard():
    context = {"files": [], "user_id": "u1"}

    # Cross-group call rejected (mcp_utilities cannot call internal machines or media visuals)
    out_cross, _ = await dispatch_tool_call(
        "mcp_utilities", {"server": "machines", "action": "list"}, context
    )
    assert "not valid" in out_cross.lower()

    # Safeguard blocks unsafe cloud_sandbox commands before runner is touched
    with (
        patch(
            "systems.ai.functions.dispatcher.check_safeguard",
            AsyncMock(
                return_value={
                    "verdict": "unsafe_input",
                    "reasoning": "Malware",
                    "violated_policy": "Malware Rce",
                }
            ),
        ),
        patch("systems.ai.functions.dispatcher.cloud_sandbox_manager.run", AsyncMock()) as mock_run,
    ):
        out_sb, _ = await dispatch_tool_call("cloud_sandbox", {"command": "rm -rf /"}, context)
        assert "blocked by safeguard policy" in out_sb.lower()
        mock_run.assert_not_called()


def test_free_mcp_zero_cooldown_and_metered_turn_burst():
    """Verify free MCP utilities allow parallel calls and metered tools allow within-turn bursts."""
    from systems.ai.mcp_client import MCP_SERVERS

    for sid, cfg in MCP_SERVERS.items():
        if cfg["group"] == "utilities":
            assert cfg["cooldown_s"] == 0.0, f"Free utility '{sid}' should have 0s cooldown"

    guard = MeteredQuotaGuard(max_hourly_spend_usd=0.25)
    t0 = 20_000.0

    # Within the same turn_id, up to turn_burst=3 back-to-back calls succeed without tripping cooldown
    for offset in (0.0, 1.0, 2.0):
        ok, reason = guard.check_and_consume(
            "sandbox:pollinations",
            "u1",
            cooldown_s=20.0,
            user_hourly_limit=6,
            global_hourly_limit=20,
            is_metered=True,
            now=t0 + offset,
            turn_id="turn_A",
            turn_burst=3,
        )
        assert ok is True, reason

    # 4th immediate call in the same turn exceeds turn_burst and hits cooldown
    ok4, reason4 = guard.check_and_consume(
        "sandbox:pollinations",
        "u1",
        cooldown_s=20.0,
        user_hourly_limit=6,
        global_hourly_limit=20,
        is_metered=True,
        now=t0 + 3.0,
        turn_id="turn_A",
        turn_burst=3,
    )
    assert ok4 is False
    assert "cooldown" in reason4.lower()

    # A brand new turn_id immediately after still respects inter-turn cooldown
    ok_new_turn, reason_new = guard.check_and_consume(
        "sandbox:pollinations",
        "u1",
        cooldown_s=20.0,
        user_hourly_limit=6,
        global_hourly_limit=20,
        is_metered=True,
        now=t0 + 5.0,
        turn_id="turn_B",
        turn_burst=3,
    )
    assert ok_new_turn is False
    assert "cooldown" in reason_new.lower()


@pytest.mark.asyncio
async def test_dispatcher_strips_summary_and_forwards_turn_id():
    """Verify UI-only `summary` arg is stripped and `turn_id` is forwarded to MCP/cloud_sandbox."""
    context = {"files": [], "user_id": "u1", "turn_id": "turn_xyz"}

    with patch(
        "systems.ai.functions.dispatcher.mcp_client.call_tool",
        AsyncMock(return_value=("mcp ok", [])),
    ) as mock_mcp:
        out, _ = await dispatch_tool_call(
            "mcp_utilities",
            {
                "server": "research",
                "action": "call",
                "tool": "wikipedia",
                "arguments": {"q": "python"},
                "summary": "Looking up Python on Wikipedia",
            },
            context,
        )
        assert out == "mcp ok"
        assert mock_mcp.call_args.kwargs["turn_id"] == "turn_xyz"

    with (
        patch(
            "systems.ai.functions.dispatcher.check_safeguard",
            AsyncMock(return_value={"verdict": "safe"}),
        ),
        patch(
            "systems.ai.functions.dispatcher.cloud_sandbox_manager.run",
            AsyncMock(return_value="sbx ok"),
        ) as mock_sbx,
    ):
        out_sb, _ = await dispatch_tool_call(
            "cloud_sandbox",
            {"command": "echo hi", "summary": "Testing sandbox"},
            context,
        )
        assert out_sb == "sbx ok"
        assert mock_sbx.call_args.kwargs["turn_id"] == "turn_xyz"


@pytest.mark.asyncio
async def test_cloud_sandbox_output_files_exports_safe_text_and_blocks_binary():
    mgr = CloudSandboxManager()

    # Reject binary extensions, path traversal, and >4 files before spawning a sandbox.
    err_bin = await mgr.run("echo hi", output_files=["chart.png"], user_id="u1")
    assert "unsupported output_files type" in err_bin.lower()

    err_trav = await mgr.run("echo hi", output_files=["../secret.py"], user_id="u1")
    assert "invalid output_files path" in err_trav.lower()

    err_many = await mgr.run(
        "echo hi", output_files=["a.py", "b.py", "c.py", "d.py", "e.py"], user_id="u1"
    )
    assert "at most 4" in err_many.lower()

    calls: list[tuple[str, dict, int | None]] = []

    async def fake_machines(
        tool_name: str,
        arguments: dict,
        timeout: int = 20,
        *,
        max_output_chars: int | None = None,
    ):
        calls.append((tool_name, dict(arguments), max_output_chars))
        if tool_name == "create_sandbox":
            return '{"sandboxId": "sbx_export_1"}', False
        if tool_name == "run_command":
            return "built ok", False
        if tool_name == "read_file":
            if arguments["path"].endswith(".html"):
                return "<h1>Hello</h1>", False
            return "a,b\n1,2\n", False
        if tool_name == "pause_sandbox":
            return '{"status": "paused"}', False
        return "ok", False

    collected: list[discord.File] = []
    with (
        patch.object(mgr, "_machines_call", side_effect=fake_machines),
        patch(
            "systems.ai.cloud_sandbox.mcp_client.quota_guard.check_and_consume",
            return_value=(True, ""),
        ),
    ):
        out = await mgr.run(
            "python build.py",
            output_files=["index.html", "/tmp/report.csv"],
            collected_files=collected,
            user_id="u1",
        )

    assert "built ok" in out
    assert "Exported 'index.html'" in out
    assert "Exported 'report.csv'" in out
    assert [f.filename for f in collected] == ["index.html", "report.csv"]
    assert collected[0].fp.read() == b"<h1>Hello</h1>"
    assert collected[1].fp.read() == b"a,b\n1,2\n"

    read_calls = [c for c in calls if c[0] == "read_file"]
    assert len(read_calls) == 2
    assert all(c[2] == 100_000 for c in read_calls)
    assert any(c[0] == "pause_sandbox" for c in calls)
