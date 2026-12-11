# systems/ai/providers.py
"""
Provider-agnostic inference layer for Urch.
Supports Groq, Google AI Studio, and Pollinations.ai (gen.pollinations.ai unified API),
backed by the live Pollinations catalog and centralized usage tracking.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextvars import ContextVar
from typing import Any

import aiohttp

from systems.ai.catalog import (
    FALLBACK_MODEL_KEY,
    catalog,
    is_model_healthy,
)
from systems.ai.prompts import wrap_untrusted_tool_output
from systems.ai.quota import compute_quota
from systems.ai.usage import current_usage_user_id, usage_tracker
from systems.core import config

DEFAULT_PROVIDER_TIMEOUT = 90.0
DEFAULT_MAX_COMPLETION_TOKENS = 16384

# Async-task-scoped timeout so agent loops clamp HTTP waits without breaking 2-arg call_provider mocks.
current_request_timeout: ContextVar[float | None] = ContextVar(
    "current_request_timeout", default=None
)


class ProviderClientError(Exception):
    def __init__(
        self,
        status: int,
        message: str,
        *,
        error_code: str | None = None,
        retry_after: float | None = None,
        fix_url: str | None = None,
    ):
        self.status = status
        self.message = message
        self.error_code = error_code
        self.retry_after = retry_after
        self.fix_url = fix_url
        super().__init__(f"Client error {status}: {message}")


def _parse_client_error(status: int, body: str, headers: Any = None) -> ProviderClientError:
    error_code = None
    fix_url = None
    message = body
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                error_code = err.get("code")
                fix_url = err.get("fixUrl")
                if err.get("message"):
                    message = str(err["message"])
    except Exception:
        pass

    retry_after = None
    if headers is not None:
        raw_ra = headers.get("Retry-After")
        if raw_ra:
            try:
                retry_after = float(raw_ra)
            except (TypeError, ValueError):
                retry_after = None

    return ProviderClientError(
        status,
        message,
        error_code=error_code,
        retry_after=retry_after,
        fix_url=fix_url,
    )


# ── Provider Registry ─────────────────────────────────────────────────────────
_VERTEX_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)
_VERTEX_PROVIDERS = frozenset({"vertex", "vertex_anthropic", "vertex_meta"})
_VERTEX_ANTHROPIC_VERSION = "vertex-2023-10-16"
_vertex_credentials: Any = None
_vertex_auth_lock: asyncio.Lock | None = None


def _build_vertex_url(project_id: str, location: str = "global") -> str:
    loc = (location or "global").strip() or "global"
    host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
    return (
        f"https://{host}/v1/projects/{project_id}/locations/{loc}"
        "/endpoints/openapi/chat/completions"
    )


def _build_vertex_anthropic_url(project_id: str, location: str, model_id: str) -> str:
    loc = (location or "global").strip() or "global"
    host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
    return (
        f"https://{host}/v1/projects/{project_id}/locations/{loc}"
        f"/publishers/anthropic/models/{model_id}:rawPredict"
    )


def _build_vertex_meta_url(project_id: str, location: str = "global") -> str:
    loc = (location or "global").strip() or "global"
    host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
    return f"https://{host}/v1/projects/{project_id}/locations/{loc}/publishers/meta/v1/responses"


def _openai_to_responses_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Translate an OpenAI chat/completions payload to the Vertex Meta Responses API format."""
    instructions_parts: list[str] = []
    input_items: list[dict[str, Any]] = []

    for msg in payload.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")

        if role == "system":
            if isinstance(content, str) and content.strip():
                instructions_parts.append(content)
            elif isinstance(content, list):
                for p in content:
                    if isinstance(p, dict) and p.get("text"):
                        instructions_parts.append(str(p["text"]))
            continue

        if role == "tool":
            input_items.append(
                {
                    "type": "function_call_output",
                    "call_id": str(msg.get("tool_call_id") or "call_0"),
                    "output": str(content or ""),
                }
            )
            continue

        if role == "assistant":
            if isinstance(content, str) and content:
                input_items.append({"role": "assistant", "content": content})
            elif isinstance(content, list):
                text_out = "".join(
                    str(p.get("text") or "")
                    for p in content
                    if isinstance(p, dict) and p.get("text")
                )
                if text_out:
                    input_items.append({"role": "assistant", "content": text_out})
            for idx, tc in enumerate(msg.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                args = fn.get("arguments")
                if not isinstance(args, str):
                    args = json.dumps(args or {})
                input_items.append(
                    {
                        "type": "function_call",
                        "call_id": str(tc.get("id") or f"call_{idx}"),
                        "name": str(fn.get("name") or ""),
                        "arguments": args,
                    }
                )
            continue

        if role == "user":
            if isinstance(content, str):
                input_items.append({"role": "user", "content": content})
            elif isinstance(content, list):
                parts: list[dict[str, Any]] = []
                for p in content:
                    if isinstance(p, str) and p:
                        parts.append({"type": "input_text", "text": p})
                    elif isinstance(p, dict):
                        ptype = p.get("type")
                        if ptype == "text" or ("text" in p and ptype != "image_url"):
                            txt = str(p.get("text") or "")
                            if txt:
                                parts.append({"type": "input_text", "text": txt})
                        elif ptype == "image_url" or "image_url" in p:
                            img = p.get("image_url")
                            url = img.get("url") if isinstance(img, dict) else str(img or "")
                            if url:
                                parts.append({"type": "input_image", "image_url": url})
                if parts:
                    input_items.append({"role": "user", "content": parts})

    body: dict[str, Any] = {
        "model": str(payload.get("model") or ""),
        "input": input_items,
        "store": False,
    }
    if instructions_parts:
        body["instructions"] = "\n\n".join(instructions_parts)
    max_out = payload.get("max_completion_tokens") or payload.get("max_tokens")
    if max_out is not None:
        body["max_output_tokens"] = int(max_out)
    if payload.get("temperature") is not None:
        body["temperature"] = payload["temperature"]
    if payload.get("top_p") is not None:
        body["top_p"] = payload["top_p"]
    effort = payload.get("reasoning_effort")
    if effort in ("low", "medium", "high"):
        body["reasoning"] = {"effort": effort}

    if payload.get("tools"):
        resp_tools = []
        for t in payload["tools"]:
            if not isinstance(t, dict) or t.get("type") != "function":
                continue
            fn = t.get("function") or {}
            resp_tools.append(
                {
                    "type": "function",
                    "name": str(fn.get("name") or ""),
                    "description": str(fn.get("description") or ""),
                    "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
                }
            )
        if resp_tools:
            body["tools"] = resp_tools

    return body


def _responses_to_openai_response(data: dict[str, Any], model_id: str) -> dict[str, Any]:
    """Translate a Vertex Meta Responses API object into OpenAI chat/completions shape."""
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []

    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        itype = item.get("type")
        if itype == "message":
            for blk in item.get("content") or []:
                if isinstance(blk, dict) and blk.get("type") in ("output_text", "text"):
                    text_parts.append(str(blk.get("text") or ""))
        elif itype == "function_call":
            args = item.get("arguments")
            if not isinstance(args, str):
                args = json.dumps(args or {})
            tool_calls.append(
                {
                    "id": str(item.get("call_id") or item.get("id") or f"call_{len(tool_calls)}"),
                    "type": "function",
                    "function": {
                        "name": str(item.get("name") or ""),
                        "arguments": args,
                    },
                }
            )

    if not text_parts and isinstance(data.get("output_text"), str):
        text_parts.append(data["output_text"])

    status = str(data.get("status") or "")
    inc = data.get("incomplete_details") or {}
    if tool_calls:
        finish_reason = "tool_calls"
    elif status == "incomplete" and inc.get("reason") == "max_output_tokens":
        finish_reason = "length"
    else:
        finish_reason = "stop"

    message: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts)}
    if tool_calls:
        message["tool_calls"] = tool_calls

    usage = data.get("usage") or {}
    in_tokens = int(usage.get("input_tokens") or 0)
    out_tokens = int(usage.get("output_tokens") or 0)
    in_details = usage.get("input_tokens_details") or {}
    cached_tokens = int(in_details.get("cached_tokens") or 0) if isinstance(in_details, dict) else 0

    return {
        "id": data.get("id") or "",
        "model": model_id,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {
            "prompt_tokens": in_tokens,
            "completion_tokens": out_tokens,
            "prompt_tokens_details": {"cached_tokens": cached_tokens},
        },
    }


def _openai_part_to_anthropic_block(part: Any) -> dict[str, Any] | None:
    if isinstance(part, str):
        return {"type": "text", "text": part} if part else None
    if not isinstance(part, dict):
        return None
    ptype = part.get("type")
    if ptype == "text":
        txt = str(part.get("text") or "")
        return {"type": "text", "text": txt} if txt else None
    if ptype == "image_url" or "image_url" in part:
        img = part.get("image_url")
        url = img.get("url") if isinstance(img, dict) else str(img or "")
        if not url:
            return None
        if url.startswith("data:") and ";base64," in url:
            header, b64 = url.split(";base64,", 1)
            media_type = header[5:] or "image/png"
            return {
                "type": "image",
                "source": {"type": "base64", "media_type": media_type, "data": b64},
            }
        return {"type": "image", "source": {"type": "url", "url": url}}
    if "text" in part:
        txt = str(part["text"] or "")
        return {"type": "text", "text": txt} if txt else None
    return None


def _openai_to_anthropic_payload(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Translate an OpenAI chat/completions payload to Vertex Anthropic rawPredict format."""
    model_id = str(payload.get("model") or "")
    system_parts: list[str] = []
    messages: list[dict[str, Any]] = []

    def _append_msg(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": blocks})

    for msg in payload.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")

        if role == "system":
            if isinstance(content, str) and content.strip():
                system_parts.append(content)
            elif isinstance(content, list):
                for p in content:
                    if isinstance(p, dict) and p.get("text"):
                        system_parts.append(str(p["text"]))
            continue

        if role == "tool":
            tool_block = {
                "type": "tool_result",
                "tool_use_id": str(msg.get("tool_call_id") or "tool_call"),
                "content": str(content or ""),
            }
            _append_msg("user", [tool_block])
            continue

        blocks: list[dict[str, Any]] = []
        if isinstance(content, str):
            if content:
                blocks.append({"type": "text", "text": content})
        elif isinstance(content, list):
            for p in content:
                blk = _openai_part_to_anthropic_block(p)
                if blk is not None:
                    blocks.append(blk)

        if role == "assistant" and msg.get("tool_calls"):
            for tc in msg["tool_calls"]:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments")
                if isinstance(raw_args, dict):
                    parsed_args = raw_args
                elif isinstance(raw_args, str) and raw_args.strip():
                    try:
                        parsed_args = json.loads(raw_args)
                    except Exception:
                        parsed_args = {}
                else:
                    parsed_args = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(tc.get("id") or f"call_{len(blocks)}"),
                        "name": str(fn.get("name") or ""),
                        "input": parsed_args if isinstance(parsed_args, dict) else {},
                    }
                )

        if role in ("user", "assistant"):
            _append_msg(role, blocks)

    max_tokens = int(payload.get("max_completion_tokens") or payload.get("max_tokens") or 8192)
    body: dict[str, Any] = {
        "anthropic_version": _VERTEX_ANTHROPIC_VERSION,
        "max_tokens": max(1, min(max_tokens, 8192)),
        "messages": messages,
    }
    if system_parts:
        body["system"] = "\n\n".join(system_parts)
    if payload.get("temperature") is not None:
        body["temperature"] = payload["temperature"]
    if payload.get("top_p") is not None:
        body["top_p"] = payload["top_p"]

    if payload.get("tools"):
        anth_tools = []
        for t in payload["tools"]:
            if not isinstance(t, dict) or t.get("type") != "function":
                continue
            fn = t.get("function") or {}
            anth_tools.append(
                {
                    "name": str(fn.get("name") or ""),
                    "description": str(fn.get("description") or ""),
                    "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
                }
            )
        if anth_tools:
            body["tools"] = anth_tools

    return model_id, body


def _anthropic_to_openai_response(data: dict[str, Any], model_id: str) -> dict[str, Any]:
    """Translate a Vertex Anthropic rawPredict response into OpenAI chat/completions shape."""
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for blk in data.get("content") or []:
        if not isinstance(blk, dict):
            continue
        btype = blk.get("type")
        if btype == "text":
            text_parts.append(str(blk.get("text") or ""))
        elif btype == "tool_use":
            tool_calls.append(
                {
                    "id": str(blk.get("id") or f"call_{len(tool_calls)}"),
                    "type": "function",
                    "function": {
                        "name": str(blk.get("name") or ""),
                        "arguments": json.dumps(blk.get("input") or {}),
                    },
                }
            )

    stop_map = {
        "end_turn": "stop",
        "stop_sequence": "stop",
        "max_tokens": "length",
        "tool_use": "tool_calls",
    }
    finish_reason = stop_map.get(str(data.get("stop_reason") or ""), "stop")
    message: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts)}
    if tool_calls:
        message["tool_calls"] = tool_calls

    usage = data.get("usage") or {}
    uncached_in = int(usage.get("input_tokens") or 0)
    cached_in = int(usage.get("cache_read_input_tokens") or 0)
    out_tokens = int(usage.get("output_tokens") or 0)
    return {
        "id": data.get("id") or "",
        "model": model_id,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {
            "prompt_tokens": uncached_in + cached_in,
            "completion_tokens": out_tokens,
            "prompt_tokens_details": {"cached_tokens": cached_in},
        },
    }


def _refresh_vertex_token_sync() -> str:
    """Resolve and refresh ADC token synchronously (called via asyncio.to_thread)."""
    global _vertex_credentials
    import google.auth
    from google.auth.transport.requests import Request

    if _vertex_credentials is None:
        creds, _ = google.auth.default(scopes=list(_VERTEX_SCOPES))
        _vertex_credentials = creds
    if not _vertex_credentials.valid or not _vertex_credentials.token:
        _vertex_credentials.refresh(Request())
    if not _vertex_credentials.token:
        raise RuntimeError("ADC returned an empty access token for Agent Platform (Vertex).")
    return str(_vertex_credentials.token)


async def _get_vertex_access_token() -> str:
    """Return a valid ADC OAuth2 bearer token without blocking the asyncio event loop."""
    global _vertex_auth_lock
    if _vertex_credentials is not None and _vertex_credentials.valid and _vertex_credentials.token:
        return str(_vertex_credentials.token)
    if _vertex_auth_lock is None:
        _vertex_auth_lock = asyncio.Lock()
    async with _vertex_auth_lock:
        if (
            _vertex_credentials is not None
            and _vertex_credentials.valid
            and _vertex_credentials.token
        ):
            return str(_vertex_credentials.token)
        return await asyncio.to_thread(_refresh_vertex_token_sync)


PROVIDERS: dict[str, dict[str, Any]] = {
    "groq": {
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "api_key": config.GROQ_API_KEY,
    },
    "pollinations": {
        "url": "https://gen.pollinations.ai/v1/chat/completions",
        "image_url": "https://gen.pollinations.ai/v1/images/generations",
        "audio_url": "https://gen.pollinations.ai/v1/audio/speech",
        "transcribe_url": "https://gen.pollinations.ai/v1/audio/transcriptions",
        "decisions_url": "https://gen.pollinations.ai/alpha/decisions",
        "api_key": config.POLLINATIONS_API_KEY,
    },
    "google": {
        "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "api_key": config.GOOGLE_API_KEY,
    },
    "vertex": {
        "url": _build_vertex_url(
            getattr(config, "VERTEX_PROJECT_ID", ""),
            getattr(config, "VERTEX_LOCATION", "global"),
        ),
        "project_id": getattr(config, "VERTEX_PROJECT_ID", ""),
        "location": getattr(config, "VERTEX_LOCATION", "global"),
        "auth": "adc",
    },
    "vertex_anthropic": {
        "url": _build_vertex_anthropic_url(
            getattr(config, "VERTEX_PROJECT_ID", ""),
            getattr(config, "VERTEX_LOCATION", "global"),
            "{model}",
        ),
        "project_id": getattr(config, "VERTEX_PROJECT_ID", ""),
        "location": getattr(config, "VERTEX_LOCATION", "global"),
        "auth": "adc",
        "protocol": "anthropic_raw_predict",
    },
    "vertex_meta": {
        "url": _build_vertex_meta_url(
            getattr(config, "VERTEX_PROJECT_ID", ""),
            getattr(config, "VERTEX_LOCATION", "global"),
        ),
        "project_id": getattr(config, "VERTEX_PROJECT_ID", ""),
        "location": getattr(config, "VERTEX_LOCATION", "global"),
        "auth": "adc",
        "protocol": "meta_responses",
    },
}

# Live-updated registry views (mutated in-place by catalog.refresh()).
MODELS: dict[str, dict[str, Any]] = catalog.models
IMAGE_MODELS: dict[str, dict[str, Any]] = catalog.image_models
AUDIO_MODELS: dict[str, dict[str, Any]] = catalog.audio_models
DECISION_MODELS: dict[str, dict[str, Any]] = catalog.decision_models


# ── Payload Sanitizer ─────────────────────────────────────────────────────────
_CAPABILITY_FIELDS = {
    "reasoning_effort": "reasoning_effort",
    "tools": "tools",
    "response_format": "response_format",
}

_OPTIONAL_SUPPORTED_PARAMS = (
    "temperature",
    "top_p",
    "reasoning_effort",
    "response_format",
    "tools",
    "tool_choice",
    "max_completion_tokens",
)


def _extract_usage_tokens(resp: dict[str, Any]) -> tuple[int, int, int]:
    usage = resp.get("usage") if isinstance(resp, dict) else None
    if not isinstance(usage, dict):
        return 0, 0, 0
    prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached_tokens = int(
        (details.get("cached_tokens") if isinstance(details, dict) else 0)
        or usage.get("cached_tokens")
        or 0
    )
    return prompt_tokens, completion_tokens, cached_tokens


def _payload_has_images(payload: dict[str, Any]) -> bool:
    for msg in payload.get("messages") or []:
        if isinstance(msg, dict) and isinstance(msg.get("content"), list):
            for part in msg["content"]:
                if isinstance(part, dict) and (
                    part.get("type") == "image_url" or "image_url" in part
                ):
                    return True
    return False


def sanitize_payload(payload: dict, caps: dict) -> dict:
    """Return a clean copy of payload with unsupported fields and multimodal parts stripped."""
    clean = dict(payload)

    if "id" in caps:
        clean["model"] = caps["id"]

    for k, v in caps.get("extra_params", {}).items():
        clean.setdefault(k, v)

    for cap_key, payload_key in _CAPABILITY_FIELDS.items():
        if not caps.get(cap_key, False):
            clean.pop(payload_key, None)
            if payload_key == "tools":
                clean.pop("tool_choice", None)

    # Honor live Pollinations supported_parameters metadata when available.
    supported_params = caps.get("supported_parameters")
    if supported_params:
        supported_set = set(supported_params)
        for param_key in _OPTIONAL_SUPPORTED_PARAMS:
            if param_key in clean and param_key not in supported_set:
                if param_key == "max_completion_tokens" and "max_tokens" in supported_set:
                    clean["max_tokens"] = clean.pop("max_completion_tokens")
                else:
                    clean.pop(param_key, None)

    if clean.get("tools"):
        clean.pop("response_format", None)

    if clean.get("reasoning_effort") in ("Auto", "auto"):
        clean.pop("reasoning_effort", None)

    if (
        clean.get("model") in ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
        and clean.get("reasoning_effort") == "none"
    ):
        clean.pop("reasoning_effort", None)

    if "messages" in clean and isinstance(clean["messages"], list):
        sanitized_messages = []
        supports_tools = caps.get("tools", False)
        supports_vision = caps.get("vision", False)
        for msg in clean["messages"]:
            if not isinstance(msg, dict):
                sanitized_messages.append(msg)
                continue

            msg_copy = dict(msg)
            role = msg_copy.get("role")

            if not supports_vision and isinstance(msg_copy.get("content"), list):
                text_pieces = []
                for part in msg_copy["content"]:
                    if isinstance(part, dict):
                        if part.get("type") == "text":
                            txt = part.get("text", "")
                            if txt:
                                text_pieces.append(txt)
                        elif part.get("type") == "image_url" or "image_url" in part:
                            img_info = part.get("image_url", {})
                            url = (
                                img_info.get("url") if isinstance(img_info, dict) else str(img_info)
                            )
                            if url:
                                text_pieces.append(f"[Image: {url}]")
                            else:
                                text_pieces.append("[Image attached]")
                        elif "text" in part:
                            text_pieces.append(str(part["text"]))
                    elif isinstance(part, str):
                        text_pieces.append(part)
                msg_copy["content"] = "\n".join(text_pieces) if text_pieces else ""

            if not supports_tools:
                if role == "tool":
                    tool_name = msg_copy.get("name", "tool")
                    tool_content = wrap_untrusted_tool_output(
                        tool_name, str(msg_copy.get("content", ""))
                    )
                    sanitized_messages.append(
                        {
                            "role": "user",
                            "content": f"[Tool Result for {tool_name}]:\n{tool_content}",
                        }
                    )
                    continue
                elif role == "assistant" and "tool_calls" in msg_copy:
                    calls = msg_copy.pop("tool_calls", [])
                    if not msg_copy.get("content"):
                        names = ", ".join(
                            [
                                c.get("function", {}).get("name", "")
                                for c in calls
                                if isinstance(c, dict)
                            ]
                        )
                        msg_copy["content"] = f"[Invoked tools: {names}]"

            sanitized_messages.append(msg_copy)
        clean["messages"] = sanitized_messages

    return clean


# ── Global HTTP Session ───────────────────────────────────────────────────────
_session: aiohttp.ClientSession | None = None


async def get_session() -> aiohttp.ClientSession:
    """Get the shared, global aiohttp.ClientSession."""
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession()
    return _session


async def close_session():
    """Gracefully close the global aiohttp.ClientSession."""
    global _session
    if _session is not None and not _session.closed:
        await _session.close()
    _session = None


async def refresh_catalog(timeout: int = 15) -> bool:
    """Refresh the live Pollinations model catalog using the shared HTTP session."""
    session = await get_session()
    return await catalog.refresh(session=session, timeout=timeout)


# ── Low-level HTTP ────────────────────────────────────────────────────────────
async def _post(
    provider_key: str,
    payload: dict,
    timeout: float = DEFAULT_PROVIDER_TIMEOUT,
    extra_headers: dict[str, str] | None = None,
    url_override: str | None = None,
):
    """Single POST to a provider. Raises ProviderClientError on 4xx."""
    cfg = PROVIDERS[provider_key]
    headers = {
        "Content-Type": "application/json",
    }
    if cfg.get("auth") == "adc":
        if not cfg.get("project_id"):
            raise RuntimeError("VERTEX_PROJECT_ID is not configured.")
        token = await _get_vertex_access_token()
        headers["Authorization"] = f"Bearer {token}"
    elif cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    if extra_headers:
        headers.update(extra_headers)

    session = await get_session()
    protocol = cfg.get("protocol")
    if protocol == "anthropic_raw_predict":
        model_id, request_body = _openai_to_anthropic_payload(payload)
        target_url = url_override or _build_vertex_anthropic_url(
            cfg.get("project_id", ""),
            cfg.get("location", "global"),
            model_id,
        )
    elif protocol == "meta_responses":
        model_id = str(payload.get("model") or "")
        request_body = _openai_to_responses_payload(payload)
        target_url = url_override or cfg["url"]
    else:
        model_id = str(payload.get("model") or "")
        request_body = payload
        target_url = url_override or cfg["url"]

    async with session.post(
        target_url, headers=headers, json=request_body, timeout=aiohttp.ClientTimeout(total=timeout)
    ) as resp:
        if 400 <= resp.status < 500:
            body = await resp.text()
            raise _parse_client_error(resp.status, body, headers=resp.headers)
        resp.raise_for_status()
        data = await resp.json()
        if protocol == "anthropic_raw_predict":
            return _anthropic_to_openai_response(data, model_id)
        if protocol == "meta_responses":
            return _responses_to_openai_response(data, model_id)
        return data


# ── User-facing Call ──────────────────────────────────────────────────────────
async def call_provider(
    model_key: str,
    payload: dict,
    retries: int = 2,
    *,
    feature: str = "chat",
    user_id: str | None = None,
    timeout: float | None = None,
) -> tuple:
    """
    Call the provider for `model_key` with health-aware retry and fallback logic:
      1. Normal sanitized payload for the selected healthy model.
      2. On 400/parameter error, retry once with stripped optional parameters.
      3. On failure (or 402 budget / down health), walk healthy fallback chain.
    Returns (response_json, model_id_used).
    """
    resolved_key = catalog.resolve_text_key(model_key) or FALLBACK_MODEL_KEY
    model_info = MODELS.get(resolved_key, MODELS[FALLBACK_MODEL_KEY])
    provider_key = model_info["provider"]
    has_images = _payload_has_images(payload)
    has_tools = bool(payload.get("tools"))
    start_ts = time.perf_counter()

    ctx_timeout = current_request_timeout.get()
    req_timeout = max(
        5.0,
        float(
            timeout
            if timeout is not None
            else (ctx_timeout if ctx_timeout is not None else DEFAULT_PROVIDER_TIMEOUT)
        ),
    )

    skip_primary = not is_model_healthy(model_info)
    skip_stage2 = False
    last_error_code: str | None = None
    vertex_capped: bool | None = None
    allow_metered = True
    effective_uid = user_id if user_id is not None else current_usage_user_id.get()

    if not skip_primary and model_info.get("access_tier") not in ("free", "external"):
        user_allowed, q_status = await compute_quota.can_use_metered(effective_uid)
        if not user_allowed:
            print(
                f"[Provider] User {effective_uid} exhausted {q_status.get('limiting_window')} "
                f"compute quota for {model_info['id']}; falling back to free model."
            )
            skip_primary = True
            allow_metered = False
            last_error_code = "USER_QUOTA_EXHAUSTED"

    if not skip_primary and provider_key in _VERTEX_PROVIDERS:
        vertex_status = await usage_tracker.get_vertex_monthly_status()
        vertex_capped = bool(vertex_status["capped"])
        if vertex_capped:
            print(
                f"[Provider] Vertex monthly cap (${vertex_status['cap_usd']:.2f}) reached "
                f"(${vertex_status['spend_usd']:.4f} spent); falling back to free model."
            )
            skip_primary = True
            last_error_code = "VERTEX_CAP_REACHED"

    if skip_primary:
        if last_error_code not in ("VERTEX_CAP_REACHED", "USER_QUOTA_EXHAUSTED"):
            print(f"[Provider] Skipping unhealthy model {model_info['id']}; using fallback chain.")
    else:
        clean = sanitize_payload(payload, model_info)

        # Stage 1 - normal
        for attempt in range(retries):
            attempt_start = time.perf_counter()
            try:
                resp = await _post(provider_key, clean, timeout=req_timeout)
                pt, ct, cached = _extract_usage_tokens(resp)
                await usage_tracker.record(
                    feature=feature,
                    provider=provider_key,
                    model_id=model_info["id"],
                    user_id=user_id,
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    cached_tokens=cached,
                    latency_ms=(time.perf_counter() - start_ts) * 1000.0,
                    status="ok",
                    entry=model_info,
                )
                return resp, model_info["id"]
            except ProviderClientError as pce:
                last_error_code = pce.error_code or f"HTTP_{pce.status}"
                print(
                    f"[Provider] 4xx Client Error ({pce.status}/{last_error_code}) "
                    f"on attempt {attempt + 1}/{retries} for {model_info['id']} "
                    f"({provider_key}): {pce.message}"
                )
                if pce.status == 429 and attempt < retries - 1:
                    await asyncio.sleep(min(pce.retry_after or (2.0 + attempt * 2), 5.0))
                    continue
                if pce.status in (402, 422):
                    skip_stage2 = True
                break
            except Exception as e:
                last_error_code = type(e).__name__
                print(
                    f"[Provider] Attempt {attempt + 1}/{retries} failed "
                    f"for {model_info['id']} ({provider_key}): {e}"
                )
                if (
                    isinstance(e, (TimeoutError, asyncio.TimeoutError))
                    and (time.perf_counter() - attempt_start) >= req_timeout * 0.8
                ):
                    # Avoid burning another full timeout window on an already-hung upstream model.
                    skip_stage2 = True
                    break
                if attempt < retries - 1:
                    await asyncio.sleep(2 + attempt * 2)
                else:
                    break

        # Stage 2 - stripped parameters
        if not skip_stage2:
            print(f"[Provider] Retrying {model_info['id']} with stripped parameters...")
            stripped_payload = dict(payload)
            for k in ["temperature", "top_p", "reasoning_effort", "max_completion_tokens"]:
                stripped_payload.pop(k, None)
            clean_stripped = sanitize_payload(stripped_payload, model_info)
            try:
                resp = await _post(provider_key, clean_stripped, timeout=req_timeout)
                pt, ct, cached = _extract_usage_tokens(resp)
                await usage_tracker.record(
                    feature=feature,
                    provider=provider_key,
                    model_id=model_info["id"],
                    user_id=user_id,
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    cached_tokens=cached,
                    latency_ms=(time.perf_counter() - start_ts) * 1000.0,
                    status="ok",
                    entry=model_info,
                )
                return resp, model_info["id"]
            except Exception as e:
                last_error_code = (
                    e.error_code
                    if isinstance(e, ProviderClientError) and e.error_code
                    else type(e).__name__
                )
                print(f"[Provider] Stripped parameters retry failed for {model_info['id']}: {e}")

    # Stage 3 - health-ordered fallback chain
    if vertex_capped is None:
        vertex_capped = await usage_tracker.is_vertex_capped()
    if allow_metered and effective_uid is not None:
        allow_metered, _ = await compute_quota.can_use_metered(effective_uid)
    fallback_keys = catalog.get_fallback_chain(
        exclude_key=resolved_key,
        require_vision=has_images,
        require_tools=has_tools,
        allow_vertex=(not vertex_capped) and allow_metered,
        allow_metered=allow_metered,
    )
    if not fallback_keys:
        fallback_keys = [FALLBACK_MODEL_KEY]

    last_exc: Exception | None = None
    for fb_key in fallback_keys[:3]:
        fallback = MODELS[fb_key]
        if fallback.get("provider") in _VERTEX_PROVIDERS and (vertex_capped or not allow_metered):
            continue
        if not allow_metered and fallback.get("access_tier") not in ("free", "external"):
            continue
        print(f"⚠️ All stages failed. Falling back to {fallback['id']}")
        raw_fallback: dict[str, Any] = {
            "messages": payload.get("messages", []),
            "temperature": payload.get("temperature", 0.7),
            "top_p": payload.get("top_p", 1.0),
            "max_completion_tokens": payload.get(
                "max_completion_tokens", DEFAULT_MAX_COMPLETION_TOKENS
            ),
        }
        if has_tools and fallback.get("tools"):
            raw_fallback["tools"] = payload["tools"]
            if "tool_choice" in payload:
                raw_fallback["tool_choice"] = payload["tool_choice"]
        fallback_payload = sanitize_payload(raw_fallback, fallback)
        try:
            resp = await _post(fallback["provider"], fallback_payload, timeout=req_timeout)
            pt, ct, cached = _extract_usage_tokens(resp)
            await usage_tracker.record(
                feature=feature,
                provider=fallback["provider"],
                model_id=fallback["id"],
                user_id=user_id,
                prompt_tokens=pt,
                completion_tokens=ct,
                cached_tokens=cached,
                latency_ms=(time.perf_counter() - start_ts) * 1000.0,
                status="fallback",
                error_code=last_error_code,
                entry=fallback,
            )
            return resp, fallback["id"]
        except Exception as e:
            last_exc = e
            print(f"[Provider] Fallback {fallback['id']} failed: {e}")

    await usage_tracker.record(
        feature=feature,
        provider=provider_key,
        model_id=model_info["id"],
        user_id=user_id,
        latency_ms=(time.perf_counter() - start_ts) * 1000.0,
        status="error",
        error_code=last_error_code or (type(last_exc).__name__ if last_exc else "ERROR"),
        entry=model_info,
    )
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"All provider stages failed for {model_info['id']}")


# ── Internal Call ─────────────────────────────────────────────────────────────
async def call_model_direct(
    provider_key: str,
    model_id: str,
    payload: dict,
    caps: dict = None,
    timeout: int = 20,
    retries: int = 2,
    *,
    feature: str = "direct",
    user_id: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict:
    """Direct provider call for internal infrastructure models (router, safeguard)."""
    clean = dict(payload)
    clean["model"] = model_id
    if caps:
        for k, v in caps.get("extra_params", {}).items():
            clean.setdefault(k, v)
        for cap_key, payload_key in _CAPABILITY_FIELDS.items():
            if not caps.get(cap_key, False):
                clean.pop(payload_key, None)
                if payload_key == "tools":
                    clean.pop("tool_choice", None)

    start_ts = time.perf_counter()
    last_exc = None
    for attempt in range(retries):
        try:
            resp = await _post(provider_key, clean, timeout=timeout, extra_headers=extra_headers)
            pt, ct, cached = _extract_usage_tokens(resp)
            await usage_tracker.record(
                feature=feature,
                provider=provider_key,
                model_id=model_id,
                user_id=user_id,
                prompt_tokens=pt,
                completion_tokens=ct,
                cached_tokens=cached,
                latency_ms=(time.perf_counter() - start_ts) * 1000.0,
                status="ok",
            )
            return resp
        except ProviderClientError as pce:
            last_exc = pce
            print(
                f"[Provider:Direct] Attempt {attempt + 1}/{retries} "
                f"failed for {model_id} ({provider_key}): {pce}"
            )
            if pce.status == 429 and attempt < retries - 1:
                await asyncio.sleep(min(pce.retry_after or (1.0 + attempt), 5.0))
                continue
            if pce.status in (400, 401, 402, 403, 422):
                break
        except Exception as e:
            last_exc = e
            print(
                f"[Provider:Direct] Attempt {attempt + 1}/{retries} "
                f"failed for {model_id} ({provider_key}): {e}"
            )
            if attempt < retries - 1:
                await asyncio.sleep(1 + attempt)

    await usage_tracker.record(
        feature=feature,
        provider=provider_key,
        model_id=model_id,
        user_id=user_id,
        latency_ms=(time.perf_counter() - start_ts) * 1000.0,
        status="error",
        error_code=(
            last_exc.error_code
            if isinstance(last_exc, ProviderClientError) and last_exc.error_code
            else (type(last_exc).__name__ if last_exc else "ERROR")
        ),
    )
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Direct model call failed with 0 retries configured for {model_id}")


# ── Streaming Call ────────────────────────────────────────────────────────────
async def call_provider_stream(
    model_key: str,
    payload: dict,
    retries: int = 2,
    *,
    feature: str = "chat_stream",
    user_id: str | None = None,
):
    """Call the provider for `model_key` and yield text chunks with health-aware fallback."""
    resolved_key = catalog.resolve_text_key(model_key) or FALLBACK_MODEL_KEY
    model_info = MODELS.get(resolved_key, MODELS[FALLBACK_MODEL_KEY])
    provider_key = model_info["provider"]
    clean = sanitize_payload(payload, model_info)
    clean["stream"] = True

    cfg = PROVIDERS[provider_key]
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"

    session = await get_session()
    start_ts = time.perf_counter()
    stream_usage = {"prompt": 0, "completion": 0, "cached": 0}

    async def consume_stream(response):
        async for line in response.content:
            line_text = line.decode("utf-8").strip()
            if not line_text:
                continue
            if line_text.startswith("data: "):
                data_str = line_text[6:]
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                    if isinstance(chunk, dict) and chunk.get("usage"):
                        pt, ct, cached = _extract_usage_tokens(chunk)
                        stream_usage["prompt"] = max(stream_usage["prompt"], pt)
                        stream_usage["completion"] = max(stream_usage["completion"], ct)
                        stream_usage["cached"] = max(stream_usage["cached"], cached)
                    if "choices" in chunk and chunk["choices"]:
                        delta = chunk["choices"][0].get("delta", {})
                        content = delta.get("content", "")
                        if content:
                            yield content
                except json.JSONDecodeError:
                    continue

    success = False
    yielded_any = False
    skip_primary = not is_model_healthy(model_info)
    skip_stage2 = False

    if not skip_primary:
        for attempt in range(retries):
            try:
                async with session.post(
                    cfg["url"],
                    headers=headers,
                    json=clean,
                    timeout=aiohttp.ClientTimeout(total=DEFAULT_PROVIDER_TIMEOUT),
                ) as resp:
                    if 400 <= resp.status < 500:
                        body = await resp.text()
                        raise _parse_client_error(resp.status, body, headers=resp.headers)
                    resp.raise_for_status()
                    async for chunk in consume_stream(resp):
                        yielded_any = True
                        yield chunk
                    success = True
                    await usage_tracker.record(
                        feature=feature,
                        provider=provider_key,
                        model_id=model_info["id"],
                        user_id=user_id,
                        prompt_tokens=stream_usage["prompt"],
                        completion_tokens=stream_usage["completion"],
                        cached_tokens=stream_usage["cached"],
                        latency_ms=(time.perf_counter() - start_ts) * 1000.0,
                        status="ok",
                        entry=model_info,
                    )
                    return
            except ProviderClientError as pce:
                print(
                    f"[Provider:Stream] 4xx Client Error ({pce.status}) "
                    f"on attempt {attempt + 1}/{retries}: {pce.message}"
                )
                if yielded_any:
                    return
                if pce.status == 429 and attempt < retries - 1:
                    await asyncio.sleep(min(pce.retry_after or (2.0 + attempt * 2), 5.0))
                    continue
                if pce.status in (402, 422):
                    skip_stage2 = True
                break
            except Exception as e:
                print(f"[Provider:Stream] Attempt {attempt + 1}/{retries} failed: {e}")
                if yielded_any:
                    return
                if attempt < retries - 1:
                    await asyncio.sleep(2 + attempt * 2)

        if not success and not yielded_any and not skip_stage2:
            print(f"[Provider:Stream] Retrying {model_info['id']} with stripped parameters...")
            stripped_payload = dict(payload)
            for k in ["temperature", "top_p", "reasoning_effort", "max_completion_tokens"]:
                stripped_payload.pop(k, None)
            clean_stripped = sanitize_payload(stripped_payload, model_info)
            clean_stripped["stream"] = True
            try:
                async with session.post(
                    cfg["url"],
                    headers=headers,
                    json=clean_stripped,
                    timeout=aiohttp.ClientTimeout(total=DEFAULT_PROVIDER_TIMEOUT),
                ) as resp:
                    if 400 <= resp.status < 500:
                        body = await resp.text()
                        raise _parse_client_error(resp.status, body, headers=resp.headers)
                    resp.raise_for_status()
                    async for chunk in consume_stream(resp):
                        yielded_any = True
                        yield chunk
                    success = True
                    await usage_tracker.record(
                        feature=feature,
                        provider=provider_key,
                        model_id=model_info["id"],
                        user_id=user_id,
                        prompt_tokens=stream_usage["prompt"],
                        completion_tokens=stream_usage["completion"],
                        cached_tokens=stream_usage["cached"],
                        latency_ms=(time.perf_counter() - start_ts) * 1000.0,
                        status="ok",
                        entry=model_info,
                    )
                    return
            except Exception as e:
                print(
                    f"[Provider:Stream] Stripped parameters retry failed for {model_info['id']}: {e}"
                )
                if yielded_any:
                    return

    if not success and not yielded_any:
        fallback_keys = catalog.get_fallback_chain(
            exclude_key=resolved_key,
            require_vision=_payload_has_images(payload),
        )
        fb_key = fallback_keys[0] if fallback_keys else FALLBACK_MODEL_KEY
        fallback = MODELS[fb_key]
        print(f"⚠️ [Provider:Stream] Falling back to {fallback['id']}")
        fallback_payload = sanitize_payload(
            {
                "messages": payload.get("messages", []),
                "temperature": payload.get("temperature", 0.7),
                "top_p": payload.get("top_p", 1.0),
                "max_completion_tokens": payload.get(
                    "max_completion_tokens", DEFAULT_MAX_COMPLETION_TOKENS
                ),
            },
            fallback,
        )
        fallback_payload["stream"] = True

        f_cfg = PROVIDERS[fallback["provider"]]
        f_headers = {"Content-Type": "application/json"}
        if f_cfg.get("api_key"):
            f_headers["Authorization"] = f"Bearer {f_cfg['api_key']}"

        async with session.post(
            f_cfg["url"],
            headers=f_headers,
            json=fallback_payload,
            timeout=aiohttp.ClientTimeout(total=DEFAULT_PROVIDER_TIMEOUT),
        ) as resp:
            resp.raise_for_status()
            async for chunk in consume_stream(resp):
                yield chunk
            await usage_tracker.record(
                feature=feature,
                provider=fallback["provider"],
                model_id=fallback["id"],
                user_id=user_id,
                prompt_tokens=stream_usage["prompt"],
                completion_tokens=stream_usage["completion"],
                cached_tokens=stream_usage["cached"],
                latency_ms=(time.perf_counter() - start_ts) * 1000.0,
                status="fallback",
                entry=fallback,
            )
