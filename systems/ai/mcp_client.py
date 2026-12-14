# systems/ai/mcp_client.py
"""
Pure-aiohttp Streamable HTTP client for Pollinations-hosted MCP servers.
Enforces strict URL allowlisting, per-user/global anti-drain quotas, output truncation,
and safe bounded attachment downloads for rendered media.
"""

from __future__ import annotations

import base64
import io
import json
import re
import time
from collections import defaultdict, deque
from typing import Any
from urllib.parse import urlparse

import aiohttp
import discord

from systems.ai.providers import PROVIDERS, get_session
from systems.ai.quota import compute_quota, format_exhausted_notice
from systems.ai.usage import usage_tracker

MCP_BASE_URL = "https://gen.pollinations.ai/mcp"
ALLOWED_MEDIA_HOSTS = frozenset({"media.pollinations.ai", "gen.pollinations.ai"})

MAX_MCP_OUTPUT_CHARS = 5500
MAX_MEDIA_DOWNLOAD_BYTES = 8 * 1024 * 1024
SCHEMA_CACHE_TTL_SECONDS = 1800.0

# Hard-allowlisted Pollinations MCP servers with pricing and anti-drain quota profiles.
MCP_SERVERS: dict[str, dict[str, Any]] = {
    # ── Free Public Utility Packs (0 Pollen) ──────────────────────────────────
    "calculators": {
        "name": "Calculators",
        "group": "utilities",
        "access_tier": "free",
        "pricing": {},
        "description": "Timezones, cron schedules, Unicode, WCAG contrast, QR codes, hashes, currency rates, unit/base math.",
        "cooldown_s": 0.0,
        "user_hourly_limit": 60,
        "global_hourly_limit": 400,
    },
    "research": {
        "name": "Research",
        "group": "utilities",
        "access_tier": "free",
        "pricing": {},
        "description": "Wikipedia, Wiktionary, Wikidata, RFCs, arXiv, PubMed, Crossref, OpenLibrary, World Bank.",
        "cooldown_s": 0.0,
        "user_hourly_limit": 60,
        "global_hourly_limit": 400,
    },
    "packages": {
        "name": "Packages",
        "group": "utilities",
        "access_tier": "free",
        "pricing": {},
        "description": "npm/PyPI/Crates/Go/NuGet/Homebrew versions, OSV vulnerabilities, EOL dates, SPDX licenses, Hugging Face.",
        "cooldown_s": 0.0,
        "user_hourly_limit": 60,
        "global_hourly_limit": 400,
    },
    "news": {
        "name": "News & Feeds",
        "group": "utilities",
        "access_tier": "free",
        "pricing": {},
        "description": "Hacker News, Lobsters, RSS/Atom feeds, Wayback snapshots, USGS earthquakes, weather alerts.",
        "cooldown_s": 0.0,
        "user_hourly_limit": 60,
        "global_hourly_limit": 400,
    },
    "network": {
        "name": "Network",
        "group": "utilities",
        "access_tier": "free",
        "pricing": {},
        "description": "DNS lookups, HTTP header/redirect probes, CIDR/subnet math, ASN/domain/IP WHOIS & RDAP.",
        "cooldown_s": 0.0,
        "user_hourly_limit": 40,
        "global_hourly_limit": 250,
    },
    # ── Low-Cost Metered Media Packs (Quest Pollen, strict anti-drain limits) ─
    "visuals": {
        "name": "Visuals",
        "group": "media",
        "access_tier": "quest",
        "pricing": {"runtimePerSecond": "0.000025"},
        "description": "Render Vega-Lite charts (renderChart), Mermaid diagrams (renderDiagram), and PNG tables (renderTable).",
        "cooldown_s": 10.0,
        "turn_burst": 4,
        "user_hourly_limit": 0,
        "global_hourly_limit": 40,
    },
    "ffmpeg": {
        "name": "FFmpeg",
        "group": "media",
        "access_tier": "quest",
        "pricing": {"runtimePerSecond": "0.00000778"},
        "description": "Probe (probeMedia) or trim/convert/compress/remix public HTTPS audio/video (runFfmpeg).",
        "cooldown_s": 15.0,
        "turn_burst": 3,
        "user_hourly_limit": 0,
        "global_hourly_limit": 25,
    },
    # ── Internal-only: wrapped exclusively by systems/ai/cloud_sandbox.py ─────
    "machines": {
        "name": "Machines",
        "group": "internal",
        "access_tier": "quest",
        "pricing": {},
        "description": "Internal backend for guarded Pollinations Linux sandboxes.",
        "cooldown_s": 0.0,
        "user_hourly_limit": 999,
        "global_hourly_limit": 999,
    },
}

_MEDIA_URL_RE = re.compile(r"https://(?:media|gen)\.pollinations\.ai/[^\s\"'<>)\]]+")


class MeteredQuotaGuard:
    """Enforces per-user cooldowns, per-user/global hourly call caps, and hourly Quest spend caps."""

    def __init__(self, max_hourly_spend_usd: float = 0.25) -> None:
        self.max_hourly_spend_usd = max_hourly_spend_usd
        self._user_events: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._global_events: dict[str, deque[float]] = defaultdict(deque)
        self._spend_events: deque[tuple[float, float]] = deque()
        self._last_turn_id: dict[tuple[str, str], str] = {}
        self._turn_counts: dict[tuple[str, str, str], tuple[float, int]] = {}

    def _prune(self, dq: deque[float], cutoff: float) -> None:
        while dq and dq[0] < cutoff:
            dq.popleft()

    def _prune_spend(self, cutoff: float) -> float:
        while self._spend_events and self._spend_events[0][0] < cutoff:
            self._spend_events.popleft()
        return sum(cost for _, cost in self._spend_events)

    def _prune_turns(self, ts: float) -> None:
        if len(self._turn_counts) < 64:
            return
        cutoff = ts - 600.0
        stale = [k for k, (last_ts, _) in self._turn_counts.items() if last_ts < cutoff]
        for k in stale:
            del self._turn_counts[k]

    def check_and_consume(
        self,
        bucket_key: str,
        user_id: str | None,
        *,
        cooldown_s: float,
        user_hourly_limit: int | None = None,
        global_hourly_limit: int,
        is_metered: bool,
        now: float | None = None,
        turn_id: str | None = None,
        turn_burst: int = 1,
    ) -> tuple[bool, str]:
        """Atomically check anti-drain limits and consume one slot if allowed."""
        ts = now if now is not None else time.time()
        cutoff = ts - 3600.0
        uid = str(user_id or "anonymous")
        self._prune_turns(ts)

        if is_metered:
            hourly_spend = self._prune_spend(cutoff)
            if hourly_spend >= self.max_hourly_spend_usd:
                return (
                    False,
                    f"Hourly metered budget cap (${self.max_hourly_spend_usd:.2f}/hr) reached. Try again later.",
                )

        g_dq = self._global_events[bucket_key]
        self._prune(g_dq, cutoff)
        if len(g_dq) >= global_hourly_limit:
            return (
                False,
                f"Global hourly limit ({global_hourly_limit}/hr) for '{bucket_key}' reached. Try again later.",
            )

        u_key = (bucket_key, uid)
        u_dq = self._user_events[u_key]
        self._prune(u_dq, cutoff)

        if user_hourly_limit and user_hourly_limit > 0 and len(u_dq) >= user_hourly_limit:
            return (
                False,
                f"Your hourly limit ({user_hourly_limit}/hr) for '{bucket_key}' was reached.",
            )

        t_key = (bucket_key, uid, turn_id) if turn_id else None
        prev_turn_count = self._turn_counts[t_key][1] if t_key and t_key in self._turn_counts else 0
        # Allow back-to-back retries/iterations within the same agent turn without tripping inter-turn cooldown.
        within_turn_burst = (
            bool(turn_id)
            and turn_burst > 1
            and self._last_turn_id.get(u_key) == turn_id
            and prev_turn_count < turn_burst
        )

        if cooldown_s > 0 and u_dq and not within_turn_burst:
            elapsed = ts - u_dq[-1]
            if elapsed < cooldown_s:
                wait = cooldown_s - elapsed
                return False, f"Cooldown active for '{bucket_key}'. Wait {wait:.1f}s."

        u_dq.append(ts)
        g_dq.append(ts)
        if turn_id and t_key is not None:
            self._last_turn_id[u_key] = turn_id
            self._turn_counts[t_key] = (ts, prev_turn_count + 1)
        else:
            self._last_turn_id.pop(u_key, None)
        return True, ""

    def record_spend(self, cost_usd: float, now: float | None = None) -> None:
        if cost_usd <= 0:
            return
        ts = now if now is not None else time.time()
        self._spend_events.append((ts, cost_usd))
        self._prune_spend(ts - 3600.0)

    def get_snapshot(self, now: float | None = None) -> dict[str, Any]:
        ts = now if now is not None else time.time()
        cutoff = ts - 3600.0
        spend_1h = self._prune_spend(cutoff)
        bucket_counts: dict[str, int] = {}
        for key, dq in self._global_events.items():
            self._prune(dq, cutoff)
            if dq:
                bucket_counts[key] = len(dq)
        return {
            "hourly_spend_usd": round(spend_1h, 6),
            "max_hourly_spend_usd": self.max_hourly_spend_usd,
            "hourly_calls_by_bucket": bucket_counts,
        }


def parse_mcp_http_payload(content_type: str, raw_text: str) -> dict[str, Any]:
    """Parse Streamable HTTP MCP response from either text/event-stream or application/json."""
    ct = (content_type or "").lower()
    if "text/event-stream" in ct:
        last_obj: dict[str, Any] | None = None
        for line in raw_text.splitlines():
            if line.startswith("data:"):
                chunk = line[5:].strip()
                if not chunk or chunk == "[DONE]":
                    continue
                try:
                    parsed = json.loads(chunk)
                    if isinstance(parsed, dict):
                        last_obj = parsed
                except json.JSONDecodeError:
                    continue
        if last_obj is not None:
            return last_obj
        raise ValueError("Empty or malformed SSE MCP response")

    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        raise ValueError("MCP response was not a JSON object")
    return parsed


def _ext_from_content_type(content_type: str, fallback: str = "png") -> str:
    ct = (content_type or "").lower()
    if "png" in ct:
        return "png"
    if "jpeg" in ct or "jpg" in ct:
        return "jpg"
    if "webp" in ct:
        return "webp"
    if "gif" in ct:
        return "gif"
    if "svg" in ct:
        return "svg"
    if "mp4" in ct:
        return "mp4"
    if "webm" in ct:
        return "webm"
    if "mpeg" in ct or "mp3" in ct:
        return "mp3"
    if "wav" in ct:
        return "wav"
    if "ogg" in ct:
        return "ogg"
    return fallback


async def _download_allowed_media(
    url: str, session: aiohttp.ClientSession, prefix: str = "mcp_media"
) -> discord.File | None:
    """Download a Pollinations-hosted media URL with strict host allowlist and 8MB byte ceiling."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in ALLOWED_MEDIA_HOSTS:
        return None
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
            if resp.status != 200:
                return None
            if resp.content_length and resp.content_length > MAX_MEDIA_DOWNLOAD_BYTES:
                return None
            if isinstance(resp.content, aiohttp.StreamReader):
                buf_raw = bytearray()
                async for chunk in resp.content.iter_chunked(65536):
                    buf_raw.extend(chunk)
                    if len(buf_raw) > MAX_MEDIA_DOWNLOAD_BYTES:
                        return None
                data = bytes(buf_raw)
            else:
                data = await resp.content.read(MAX_MEDIA_DOWNLOAD_BYTES + 1)
            if not data or len(data) > MAX_MEDIA_DOWNLOAD_BYTES:
                return None
            ct = resp.headers.get("Content-Type", "")
            # Only attach actual media files, not HTML/JSON error pages.
            if not any(t in ct.lower() for t in ("image/", "audio/", "video/")):
                return None
            ext = _ext_from_content_type(ct)
            buf = io.BytesIO(data)
            buf.seek(0)
            return discord.File(fp=buf, filename=f"{prefix}_{int(time.time())}.{ext}")
    except Exception as exc:
        print(f"[MCP] Media download failed for {url}: {exc}")
        return None


class PollinationsMCPClient:
    """Stateless Streamable HTTP client managing Pollinations hosted MCP servers."""

    def __init__(self) -> None:
        self.enabled: bool = True
        self.server_enabled: dict[str, bool] = {sid: True for sid in MCP_SERVERS}
        self.quota_guard = MeteredQuotaGuard(max_hourly_spend_usd=0.25)
        self._schema_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._req_counter: int = 0

    def is_server_enabled(self, server_id: str) -> bool:
        return (
            self.enabled
            and server_id in MCP_SERVERS
            and bool(self.server_enabled.get(server_id, False))
        )

    def _next_id(self) -> int:
        self._req_counter += 1
        return self._req_counter

    async def _rpc(
        self,
        server_id: str,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: int = 25,
    ) -> dict[str, Any]:
        if server_id not in MCP_SERVERS:
            raise ValueError(
                f"Server '{server_id}' is not in the allowlisted Pollinations MCP catalog."
            )

        url = f"{MCP_BASE_URL}/{server_id}"
        api_key = PROVIDERS.get("pollinations", {}).get("api_key")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        body: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id(), "method": method}
        if params is not None:
            body["params"] = params

        session = await get_session()
        async with session.post(
            url,
            headers=headers,
            json=body,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            raw_text = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"MCP HTTP {resp.status} on '{server_id}': {raw_text[:300]}")
            data = parse_mcp_http_payload(resp.headers.get("Content-Type", ""), raw_text)
            if "error" in data and data["error"]:
                err = data["error"]
                msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                raise RuntimeError(f"MCP RPC error on '{server_id}': {msg}")
            return data

    async def list_tools(self, server_id: str, force: bool = False) -> list[dict[str, Any]]:
        """Fetch and cache tool definitions for an allowlisted Pollinations MCP server."""
        if server_id not in MCP_SERVERS:
            raise ValueError(f"Unknown MCP server '{server_id}'.")

        now = time.time()
        cached = self._schema_cache.get(server_id)
        if not force and cached and (now - cached[0]) < SCHEMA_CACHE_TTL_SECONDS:
            return cached[1]

        res = await self._rpc(server_id, "tools/list", {}, timeout=15)
        tools = (res.get("result") or {}).get("tools") or []
        if isinstance(tools, list):
            self._schema_cache[server_id] = (now, tools)
            return tools
        return []

    async def describe_server(self, server_id: str, tool_name: str | None = None) -> str:
        """Return a compact schema listing for a server or one specific tool."""
        tools = await self.list_tools(server_id)
        if tool_name:
            for t in tools:
                if t.get("name") == tool_name:
                    schema = t.get("inputSchema") or {}
                    return json.dumps(
                        {
                            "server": server_id,
                            "tool": tool_name,
                            "description": t.get("description", ""),
                            "inputSchema": schema,
                        },
                        indent=2,
                    )[:MAX_MCP_OUTPUT_CHARS]
            available = ", ".join(t.get("name", "?") for t in tools[:40])
            return f"Tool '{tool_name}' not found on '{server_id}'. Available: {available}"

        lines = [f"MCP server '{server_id}' tools ({len(tools)}):"]
        for t in tools:
            props = list((t.get("inputSchema") or {}).get("properties", {}).keys())
            req = (t.get("inputSchema") or {}).get("required") or []
            desc = (t.get("description") or "").splitlines()[0][:90]
            lines.append(f"- {t.get('name')}({', '.join(props)}) [req: {', '.join(req)}]: {desc}")
        out = "\n".join(lines)
        return out[:MAX_MCP_OUTPUT_CHARS]

    async def call_tool(
        self,
        server_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        user_id: str | None = None,
        feature: str | None = None,
        timeout: int = 25,
        enforce_quota: bool = True,
        attach_media: bool = True,
        turn_id: str | None = None,
        max_output_chars: int = MAX_MCP_OUTPUT_CHARS,
    ) -> tuple[str, list[discord.File]]:
        """Invoke a tool on a Pollinations MCP server with anti-drain quotas and usage logging."""
        if server_id not in MCP_SERVERS:
            return f"Error: MCP server '{server_id}' is not allowed.", []

        if not self.is_server_enabled(server_id):
            return f"Error: MCP server '{server_id}' is currently disabled.", []

        cfg = MCP_SERVERS[server_id]
        is_metered = cfg["access_tier"] != "free"

        if enforce_quota:
            if is_metered:
                allowed_q, q_status = await compute_quota.can_use_metered(user_id)
                if not allowed_q:
                    return f"Error: {format_exhausted_notice(q_status)}.", []
            allowed, reason = self.quota_guard.check_and_consume(
                f"mcp:{server_id}",
                user_id,
                cooldown_s=float(cfg["cooldown_s"]),
                user_hourly_limit=int(cfg["user_hourly_limit"]),
                global_hourly_limit=int(cfg["global_hourly_limit"]),
                is_metered=is_metered,
                turn_id=turn_id,
                turn_burst=int(cfg.get("turn_burst", 1)),
            )
            if not allowed:
                return f"Error: {reason}", []

        start_ts = time.perf_counter()
        eff_feature = feature or f"mcp_{server_id}"
        model_id = f"mcp/{server_id}/{tool_name}"
        usage_entry = {
            "id": model_id,
            "access_tier": cfg["access_tier"],
            "pricing": cfg["pricing"],
        }

        try:
            res = await self._rpc(
                server_id,
                "tools/call",
                {"name": tool_name, "arguments": arguments or {}},
                timeout=timeout,
            )
            elapsed_s = time.perf_counter() - start_ts
            result_obj = res.get("result") or {}
            is_error = bool(result_obj.get("isError"))
            content_blocks = result_obj.get("content") or []

            text_parts: list[str] = []
            files: list[discord.File] = []
            media_urls: list[str] = []

            for block in content_blocks:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text":
                    txt = str(block.get("text") or "")
                    if txt:
                        text_parts.append(txt)
                        if attach_media:
                            media_urls.extend(_MEDIA_URL_RE.findall(txt))
                elif btype == "resource_link" and block.get("uri"):
                    uri = str(block["uri"])
                    text_parts.append(f"[Resource: {uri}]")
                    if attach_media:
                        media_urls.append(uri)
                elif btype in ("image", "audio") and block.get("data") and attach_media:
                    try:
                        raw_bytes = base64.b64decode(block["data"])
                        if 0 < len(raw_bytes) <= MAX_MEDIA_DOWNLOAD_BYTES:
                            ext = _ext_from_content_type(str(block.get("mimeType") or ""))
                            buf = io.BytesIO(raw_bytes)
                            buf.seek(0)
                            files.append(
                                discord.File(
                                    fp=buf, filename=f"{server_id}_{int(time.time())}.{ext}"
                                )
                            )
                    except Exception:
                        pass

            if attach_media and media_urls and len(files) < 4:
                session = await get_session()
                seen_urls: set[str] = set()
                for m_url in media_urls:
                    clean_url = m_url.rstrip(".,;:)")
                    if clean_url in seen_urls or len(files) >= 4:
                        continue
                    seen_urls.add(clean_url)
                    dl = await _download_allowed_media(clean_url, session, prefix=server_id)
                    if dl is not None:
                        files.append(dl)

            cost = await usage_tracker.record(
                feature=eff_feature,
                provider="pollinations",
                model_id=model_id,
                user_id=user_id,
                units=elapsed_s if is_metered else 0.0,
                modality="mcp",
                latency_ms=elapsed_s * 1000.0,
                status="error" if is_error else "ok",
                error_code="MCP_TOOL_ERROR" if is_error else None,
                entry=usage_entry,
            )
            if is_metered:
                self.quota_guard.record_spend(cost)

            cap = max(256, int(max_output_chars or MAX_MCP_OUTPUT_CHARS))
            combined = "\n".join(text_parts).strip() or "(No text output)"
            if len(combined) > cap:
                combined = combined[:cap] + "\n… (truncated)"

            # Help the LLM self-correct invalid arguments by appending the exact tool schema once.
            if is_error:
                try:
                    schema_hint = await self.describe_server(server_id, tool_name)
                    combined = f"MCP tool error: {combined}\n\nExpected schema:\n{schema_hint}"
                except Exception:
                    combined = f"MCP tool error: {combined}"

            return combined[:cap], files

        except TimeoutError:
            elapsed_s = time.perf_counter() - start_ts
            await usage_tracker.record(
                feature=eff_feature,
                provider="pollinations",
                model_id=model_id,
                user_id=user_id,
                units=elapsed_s if is_metered else 0.0,
                modality="mcp",
                latency_ms=elapsed_s * 1000.0,
                status="error",
                error_code="TIMEOUT",
                entry=usage_entry,
            )
            return f"Error: MCP call '{server_id}/{tool_name}' timed out after {timeout}s.", []
        except Exception as exc:
            elapsed_s = time.perf_counter() - start_ts
            await usage_tracker.record(
                feature=eff_feature,
                provider="pollinations",
                model_id=model_id,
                user_id=user_id,
                units=0.0,
                modality="mcp",
                latency_ms=elapsed_s * 1000.0,
                status="error",
                error_code=type(exc).__name__,
                entry=usage_entry,
            )
            return f"Error calling MCP '{server_id}/{tool_name}': {exc}", []


mcp_client = PollinationsMCPClient()
