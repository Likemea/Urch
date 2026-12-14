# systems/ai/cloud_sandbox.py
"""
Guarded Pollinations Cloud Sandbox runner (via hosted `machines` MCP).
Strictly allows ONLY `pollinations` and `pollinations-large` templates,
enforces a hard 30s timeout, per-user/global anti-drain quotas, concurrency caps,
and unconditionally pauses sandboxes when not in use ($0 paused cost).
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import time
from collections import OrderedDict
from typing import Any

import discord

from systems.ai.mcp_client import mcp_client
from systems.ai.quota import compute_quota, format_exhausted_notice
from systems.ai.usage import usage_tracker

MAX_SANDBOX_TIMEOUT_SECONDS = 30
MAX_CONCURRENT_CLOUD_SANDBOXES = 2
MAX_TRACKED_SANDBOXES = 6
MAX_UPLOAD_FILES = 5
MAX_UPLOAD_FILE_BYTES = 64 * 1024
MAX_EXPORT_FILES = 4
MAX_EXPORT_FILE_CHARS = 100_000
MAX_SANDBOX_OUTPUT_CHARS = 3500

# Text/code/web formats safely readable via machines' native text `read_file` tool.
ALLOWED_TEXT_EXPORT_EXTS = frozenset(
    {
        ".txt",
        ".md",
        ".csv",
        ".tsv",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".xml",
        ".ini",
        ".cfg",
        ".log",
        ".html",
        ".htm",
        ".css",
        ".svg",
        ".js",
        ".mjs",
        ".ts",
        ".tsx",
        ".jsx",
        ".py",
        ".sh",
        ".sql",
        ".rs",
        ".go",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".java",
        ".cs",
        ".rb",
        ".php",
        ".lua",
        ".r",
        ".tex",
        ".diff",
        ".patch",
    }
)

# Strictly allowlisted templates with live /alpha/e2b/pricing per-second rates.
ALLOWED_SANDBOX_TEMPLATES: dict[str, dict[str, Any]] = {
    "pollinations": {
        "disp": "Pollinations (2 vCPU, 2 GB)",
        "runtimePerSecond": 2 * 3.5e-6 + 2 * 1.125e-6,  # $0.00000925/s
        "cooldown_s": 20.0,
        "turn_burst": 4,
        "user_hourly_limit": 0,
        "global_hourly_limit": 20,
    },
    "pollinations-large": {
        "disp": "Pollinations Large (4 vCPU, 8 GB)",
        "runtimePerSecond": 4 * 3.5e-6 + 8 * 1.125e-6,  # $0.000023/s
        "cooldown_s": 30.0,
        "turn_burst": 2,
        "user_hourly_limit": 0,
        "global_hourly_limit": 8,
    },
}

_SANDBOX_ID_RE = re.compile(
    r'"?(?:sandboxId|sandbox_id|id)"?\s*[:=]\s*"?([a-zA-Z0-9_-]{8,64})"?', re.IGNORECASE
)


def _extract_sandbox_id(text: str) -> str | None:
    """Parse sandboxId from JSON or plain-text `create_sandbox` tool output."""
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            for key in ("sandboxId", "sandbox_id", "id"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    except json.JSONDecodeError:
        pass
    match = _SANDBOX_ID_RE.search(text)
    if match:
        return match.group(1)
    return None


def _is_safe_sandbox_path(path: str) -> bool:
    """Allow relative paths or paths under /home/user or /tmp without parent traversal."""
    clean = (path or "").strip()
    if not clean or "\x00" in clean or ".." in clean.split("/"):
        return False
    if clean.startswith("/"):
        return clean.startswith("/home/user/") or clean.startswith("/tmp/")
    return True


class CloudSandboxManager:
    """Manages guarded per-user Pollinations cloud sandboxes with mandatory pause-on-exit."""

    def __init__(self) -> None:
        self.enabled: bool = True
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_CLOUD_SANDBOXES)
        self._pool_lock = asyncio.Lock()
        # Maps (user_id, template) -> sandbox_id (LRU ordered)
        self._user_sandboxes: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._active_sandbox_ids: set[str] = set()

    async def _machines_call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        timeout: int = 20,
        *,
        max_output_chars: int | None = None,
    ) -> tuple[str, bool]:
        """Low-level call to Pollinations `machines` MCP (quota managed at sandbox level)."""
        kwargs: dict[str, Any] = {
            "timeout": timeout,
            "enforce_quota": False,
            "attach_media": False,
        }
        if max_output_chars is not None:
            kwargs["max_output_chars"] = max_output_chars
        out, _ = await mcp_client.call_tool("machines", tool_name, arguments, **kwargs)
        is_err = out.startswith("Error:") or out.startswith("MCP tool error:")
        return out, is_err

    async def _pause_sandbox_safe(self, sandbox_id: str) -> bool:
        """Pause a remote cloud sandbox so it incurs $0 while idle."""
        try:
            out, is_err = await asyncio.wait_for(
                self._machines_call("pause_sandbox", {"sandboxId": sandbox_id}, timeout=12),
                timeout=14,
            )
            if is_err:
                print(f"[CloudSandbox] Pause warning for {sandbox_id}: {out[:160]}")
                return False
            return True
        except Exception as exc:
            print(f"[CloudSandbox] Pause failed for {sandbox_id}: {exc}")
            return False
        finally:
            self._active_sandbox_ids.discard(sandbox_id)

    async def _acquire_sandbox(
        self, user_id: str, template: str, timeout_s: int
    ) -> tuple[str | None, str]:
        """Resume a paused user sandbox or create a new one with hard <=30s timeout."""
        pool_key = (user_id, template)
        existing_id: str | None = None

        async with self._pool_lock:
            existing_id = self._user_sandboxes.get(pool_key)
            if existing_id:
                self._user_sandboxes.move_to_end(pool_key)

        if existing_id:
            out, is_err = await self._machines_call(
                "connect_sandbox",
                {"sandboxId": existing_id, "timeout": timeout_s},
                timeout=20,
            )
            if not is_err:
                self._active_sandbox_ids.add(existing_id)
                return existing_id, ""
            # Stale or expired sandbox ID — discard from pool and create a fresh one.
            async with self._pool_lock:
                if self._user_sandboxes.get(pool_key) == existing_id:
                    del self._user_sandboxes[pool_key]

        out, is_err = await self._machines_call(
            "create_sandbox",
            {
                "template": template,
                "timeout": timeout_s,
                "name": f"urch-{user_id[-6:]}-{template}",
            },
            timeout=25,
        )
        if is_err:
            return None, out

        sandbox_id = _extract_sandbox_id(out)
        if not sandbox_id:
            return None, f"Could not parse sandbox ID from response: {out[:200]}"

        self._active_sandbox_ids.add(sandbox_id)

        evicted_id: str | None = None
        async with self._pool_lock:
            self._user_sandboxes[pool_key] = sandbox_id
            self._user_sandboxes.move_to_end(pool_key)
            while len(self._user_sandboxes) > MAX_TRACKED_SANDBOXES:
                _, evicted_id = self._user_sandboxes.popitem(last=False)

        if evicted_id and evicted_id != sandbox_id and evicted_id not in self._active_sandbox_ids:
            try:
                await self._machines_call("kill_sandbox", {"sandboxId": evicted_id}, timeout=10)
            except Exception:
                pass

        return sandbox_id, ""

    async def run(
        self,
        command: str,
        *,
        template: str = "pollinations",
        timeout: int = MAX_SANDBOX_TIMEOUT_SECONDS,
        files: dict[str, str] | None = None,
        output_files: list[str] | None = None,
        collected_files: list[discord.File] | None = None,
        user_id: str | None = None,
        turn_id: str | None = None,
    ) -> str:
        """Execute a shell command in an allowlisted Pollinations sandbox, then pause it."""
        if not self.enabled or not mcp_client.enabled:
            return "Error: Cloud sandboxes are currently disabled."

        tpl = str(template or "pollinations").strip().lower()
        if tpl not in ALLOWED_SANDBOX_TEMPLATES:
            allowed_list = ", ".join(sorted(ALLOWED_SANDBOX_TEMPLATES))
            return f"Error: Template '{tpl}' is not allowed. Allowed templates: {allowed_list}."

        cmd = str(command or "").strip()
        if not cmd:
            return "Error: 'command' is required for cloud_sandbox."

        try:
            timeout_s = max(1, min(MAX_SANDBOX_TIMEOUT_SECONDS, int(timeout)))
        except (TypeError, ValueError):
            timeout_s = MAX_SANDBOX_TIMEOUT_SECONDS

        if files:
            if not isinstance(files, dict) or len(files) > MAX_UPLOAD_FILES:
                return f"Error: At most {MAX_UPLOAD_FILES} files may be written per run."
            for fpath, fcontent in files.items():
                if not _is_safe_sandbox_path(str(fpath)):
                    return f"Error: Invalid sandbox file path '{fpath}'."
                if len(str(fcontent).encode("utf-8", errors="replace")) > MAX_UPLOAD_FILE_BYTES:
                    return f"Error: File '{fpath}' exceeds 64 KB limit."

        export_paths: list[str] = []
        if output_files:
            if not isinstance(output_files, list) or len(output_files) > MAX_EXPORT_FILES:
                return f"Error: At most {MAX_EXPORT_FILES} output_files may be exported per run."
            for raw_path in output_files:
                fpath = str(raw_path or "").strip()
                if not _is_safe_sandbox_path(fpath):
                    return f"Error: Invalid output_files path '{fpath}'."
                bname = os.path.basename(fpath)
                _, ext = os.path.splitext(bname.lower())
                if not bname or ext not in ALLOWED_TEXT_EXPORT_EXTS:
                    return (
                        f"Error: Unsupported output_files type '{bname or fpath}'. "
                        "Only text/code/web files (.py, .html, .js, .css, .svg, .csv, .json, .md, .txt, etc.) "
                        "can be exported from cloud_sandbox."
                    )
                export_paths.append(fpath)

        tpl_cfg = ALLOWED_SANDBOX_TEMPLATES[tpl]
        uid = str(user_id or "anonymous")
        allowed_q, q_status = await compute_quota.can_use_metered(user_id)
        if not allowed_q:
            return (
                f"Error: {format_exhausted_notice(q_status)} — "
                "cloud sandbox unavailable until reset."
            )
        allowed, reason = mcp_client.quota_guard.check_and_consume(
            f"sandbox:{tpl}",
            uid,
            cooldown_s=float(tpl_cfg["cooldown_s"]),
            user_hourly_limit=int(tpl_cfg["user_hourly_limit"]),
            global_hourly_limit=int(tpl_cfg["global_hourly_limit"]),
            is_metered=True,
            turn_id=turn_id,
            turn_burst=int(tpl_cfg.get("turn_burst", 1)),
        )
        if not allowed:
            return f"Error: {reason}"

        usage_entry = {
            "id": f"sandbox/{tpl}",
            "access_tier": "quest",
            "pricing": {"runtimePerSecond": str(tpl_cfg["runtimePerSecond"])},
        }

        async with self._semaphore:
            start_ts = time.perf_counter()
            sandbox_id: str | None = None
            status = "ok"
            error_code: str | None = None

            try:
                sandbox_id, err = await self._acquire_sandbox(uid, tpl, timeout_s)
                if not sandbox_id:
                    status = "error"
                    error_code = "SANDBOX_ACQUIRE_FAILED"
                    return f"[CloudSandbox]: Failed to start sandbox ({err[:240]})."

                if files:
                    for fpath, fcontent in files.items():
                        w_out, w_err = await self._machines_call(
                            "write_file",
                            {"sandboxId": sandbox_id, "path": str(fpath), "content": str(fcontent)},
                            timeout=10,
                        )
                        if w_err:
                            status = "error"
                            error_code = "WRITE_FAILED"
                            return f"[CloudSandbox]: Failed writing '{fpath}': {w_out[:240]}"

                out, is_err = await asyncio.wait_for(
                    self._machines_call(
                        "run_command",
                        {
                            "sandboxId": sandbox_id,
                            "command": cmd,
                            "timeoutMs": timeout_s * 1000,
                        },
                        timeout=timeout_s + 5,
                    ),
                    timeout=timeout_s + 8,
                )
                if is_err:
                    status = "error"
                    error_code = "COMMAND_ERROR"

                export_notes: list[str] = []
                if export_paths and not is_err:
                    for fpath in export_paths:
                        r_out, r_err = await self._machines_call(
                            "read_file",
                            {"sandboxId": sandbox_id, "path": fpath},
                            timeout=12,
                            max_output_chars=MAX_EXPORT_FILE_CHARS,
                        )
                        if r_err:
                            export_notes.append(f"Failed to export '{fpath}': {r_out[:120]}")
                            continue
                        bname = os.path.basename(fpath)
                        raw_bytes = r_out.encode("utf-8", errors="replace")
                        if collected_files is not None:
                            collected_files.append(
                                discord.File(fp=io.BytesIO(raw_bytes), filename=bname)
                            )
                        export_notes.append(f"Exported '{bname}' ({len(raw_bytes)} bytes)")

                cleaned = out.replace("```", "`\u200b``")
                if len(cleaned) > MAX_SANDBOX_OUTPUT_CHARS:
                    cleaned = cleaned[:MAX_SANDBOX_OUTPUT_CHARS] + "\n… (truncated)"
                if export_notes:
                    cleaned = f"{cleaned}\n\n" + "\n".join(export_notes)
                return f"[CloudSandbox:{tpl}]\n{cleaned}"

            except TimeoutError:
                status = "error"
                error_code = "TIMEOUT"
                return f"[CloudSandbox:{tpl}]: Execution timed out (hard limit {timeout_s}s)."
            except Exception as exc:
                status = "error"
                error_code = type(exc).__name__
                return f"[CloudSandbox:{tpl}]: Execution error: {exc}"
            finally:
                # Always pause the sandbox immediately when finished to avoid idle credit drain.
                if sandbox_id:
                    try:
                        await asyncio.shield(self._pause_sandbox_safe(sandbox_id))
                    except Exception:
                        pass

                elapsed_s = time.perf_counter() - start_ts
                cost = await usage_tracker.record(
                    feature="cloud_sandbox",
                    provider="pollinations",
                    model_id=f"sandbox/{tpl}",
                    user_id=uid,
                    units=elapsed_s,
                    modality="sandbox",
                    latency_ms=elapsed_s * 1000.0,
                    status=status,
                    error_code=error_code,
                    entry=usage_entry,
                )
                mcp_client.quota_guard.record_spend(cost)

    async def pause_all_active(self) -> int:
        """Pause every currently tracked active sandbox (used on shutdown and /safety emergency stop)."""
        active_ids = list(self._active_sandbox_ids)
        if not active_ids:
            return 0
        results = await asyncio.gather(
            *(self._pause_sandbox_safe(sid) for sid in active_ids),
            return_exceptions=True,
        )
        return sum(1 for r in results if r is True)

    def get_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "allowed_templates": list(ALLOWED_SANDBOX_TEMPLATES.keys()),
            "max_timeout_s": MAX_SANDBOX_TIMEOUT_SECONDS,
            "max_concurrent": MAX_CONCURRENT_CLOUD_SANDBOXES,
            "active_count": len(self._active_sandbox_ids),
            "tracked_paused_count": len(self._user_sandboxes),
        }


cloud_sandbox_manager = CloudSandboxManager()
