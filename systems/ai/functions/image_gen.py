import base64
import io
import time
import urllib.parse

import aiohttp
import discord

from systems.ai.catalog import DEFAULT_IMAGE_MODEL, catalog
from systems.ai.functions.web_fetch import (
    _pinned_dns_var,
    _resolve_and_check_url,
    _SafePinnedResolver,
)
from systems.ai.providers import PROVIDERS, _get_vertex_access_token, get_session
from systems.ai.quota import compute_quota
from systems.ai.usage import usage_tracker

MAX_IMAGE_BYTES = 10 * 1024 * 1024
VALID_NANO_BANANA_ASPECT_RATIOS = (
    "1:1",
    "16:9",
    "9:16",
    "4:3",
    "3:4",
    "4:5",
    "5:4",
    "3:2",
    "2:3",
    "21:9",
)


async def _read_bounded(response: aiohttp.ClientResponse, max_bytes: int) -> bytes | None:
    if getattr(response, "content_length", None) and response.content_length > max_bytes:
        return None
    content = getattr(response, "content", None)
    # StreamReader.read(n) returns a single chunk instead of reading to EOF, truncating larger images.
    if isinstance(content, aiohttp.StreamReader):
        buf = bytearray()
        async for chunk in content.iter_chunked(65536):
            buf.extend(chunk)
            if len(buf) > max_bytes:
                return None
        return bytes(buf)
    if content is not None and hasattr(content, "read"):
        data = await content.read(max_bytes + 1)
    else:
        data = await response.read()
    if len(data) > max_bytes:
        return None
    return data


async def _fetch_reference_image(url: str) -> tuple[bytes, str] | None:
    """Download a source image URL with SSRF + DNS-pinning defenses for image editing."""
    pinned: dict = {}
    tok = _pinned_dns_var.set(pinned)
    try:
        is_safe, err = await _resolve_and_check_url(url)
        if not is_safe:
            print(f"[ImageGen] Blocked unsafe reference image URL: {err}")
            return None

        connector = aiohttp.TCPConnector(resolver=_SafePinnedResolver(pinned))
        async with aiohttp.ClientSession(connector=connector) as ref_session:
            async with ref_session.get(
                url,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    print(f"[ImageGen] Reference image fetch HTTP {resp.status}")
                    return None
                ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if not ctype.startswith("image/"):
                    print(f"[ImageGen] Reference URL is not an image ({ctype or 'unknown'})")
                    return None
                data = await _read_bounded(resp, MAX_IMAGE_BYTES)
                if not data:
                    print("[ImageGen] Reference image exceeded 10 MB cap or was empty")
                    return None
                return data, ctype
    except Exception as exc:
        print(f"[ImageGen] Failed to fetch reference image: {exc}")
        return None
    finally:
        _pinned_dns_var.reset(tok)


def _build_vertex_generate_content_url(project_id: str, location: str, model_id: str) -> str:
    loc = (location or "global").strip() or "global"
    host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
    return (
        f"https://{host}/v1/projects/{project_id}/locations/{loc}"
        f"/publishers/google/models/{model_id}:generateContent"
    )


async def _generate_vertex_image(
    prompt: str,
    entry: dict,
    *,
    reference_image_url: str | None = None,
    aspect_ratio: str | None = None,
    user_id: str | None = None,
    feature: str = "image_gen",
) -> discord.File | None:
    """Generate or edit an image using a Vertex AI Gemini Nano Banana model."""
    cfg = PROVIDERS["vertex"]
    project_id = cfg.get("project_id", "")
    location = cfg.get("location", "global")
    canonical_model = entry["id"]

    if not project_id:
        print("[ImageGen] VERTEX_PROJECT_ID is not configured.")
        return None

    parts: list[dict] = []
    if reference_image_url:
        ref = await _fetch_reference_image(reference_image_url)
        if ref is None:
            return None
        img_bytes, mime_type = ref
        parts.append(
            {
                "inlineData": {
                    "mimeType": mime_type,
                    "data": base64.b64encode(img_bytes).decode("ascii"),
                }
            }
        )
    parts.append({"text": prompt})

    gen_config: dict = {"responseModalities": ["IMAGE", "TEXT"]}
    defaults = entry.get("generation_defaults")
    if isinstance(defaults, dict):
        for k, v in defaults.items():
            gen_config[k] = dict(v) if isinstance(v, dict) else v
    clean_ratio = str(aspect_ratio).strip() if aspect_ratio else ""
    if clean_ratio in VALID_NANO_BANANA_ASPECT_RATIOS:
        img_cfg = dict(gen_config.get("imageConfig") or {})
        img_cfg["aspectRatio"] = clean_ratio
        gen_config["imageConfig"] = img_cfg

    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": gen_config,
    }

    start_ts = time.perf_counter()
    try:
        token = await _get_vertex_access_token()
        url = _build_vertex_generate_content_url(project_id, location, canonical_model)
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        session = await get_session()
        async with session.post(
            url, headers=headers, json=body, timeout=aiohttp.ClientTimeout(total=120)
        ) as response:
            elapsed_ms = (time.perf_counter() - start_ts) * 1000.0
            if response.status != 200:
                err_txt = await response.text()
                await usage_tracker.record(
                    feature=feature,
                    provider="vertex",
                    model_id=canonical_model,
                    user_id=user_id,
                    units=0.0,
                    modality="image",
                    latency_ms=elapsed_ms,
                    status="error",
                    error_code=f"HTTP_{response.status}",
                    entry=entry,
                )
                print(
                    f"[ImageGen] Vertex {canonical_model} HTTP {response.status}: {err_txt[:200]}"
                )
                return None

            payload = await response.json()
            for cand in payload.get("candidates") or []:
                content = cand.get("content") or {}
                for part in content.get("parts") or []:
                    inline = part.get("inlineData") or part.get("inline_data")
                    if isinstance(inline, dict) and inline.get("data"):
                        raw = base64.b64decode(inline["data"])
                        if len(raw) > MAX_IMAGE_BYTES:
                            return None
                        mime = str(inline.get("mimeType") or inline.get("mime_type") or "image/png")
                        ext = "jpg" if "jpeg" in mime else ("webp" if "webp" in mime else "png")
                        await usage_tracker.record(
                            feature=feature,
                            provider="vertex",
                            model_id=canonical_model,
                            user_id=user_id,
                            units=1.0,
                            modality="image",
                            latency_ms=elapsed_ms,
                            status="ok",
                            entry=entry,
                        )
                        print(f"[ImageGen] (vertex/{canonical_model}) {prompt}")
                        buf = io.BytesIO(raw)
                        buf.seek(0)
                        return discord.File(fp=buf, filename=f"gen_{int(time.time())}.{ext}")

            await usage_tracker.record(
                feature=feature,
                provider="vertex",
                model_id=canonical_model,
                user_id=user_id,
                units=0.0,
                modality="image",
                latency_ms=elapsed_ms,
                status="error",
                error_code="NO_IMAGE_PART",
                entry=entry,
            )
            print(f"[ImageGen] Vertex {canonical_model} returned no image part.")
            return None
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - start_ts) * 1000.0
        await usage_tracker.record(
            feature=feature,
            provider="vertex",
            model_id=canonical_model,
            user_id=user_id,
            units=0.0,
            modality="image",
            latency_ms=elapsed_ms,
            status="error",
            error_code=type(exc).__name__,
            entry=entry,
        )
        print(f"[ImageGen] Vertex {canonical_model} error: {exc}")
        return None


async def generate_image(
    prompt: str,
    model: str = DEFAULT_IMAGE_MODEL,
    width: int = 512,
    height: int = 512,
    *,
    user_id: str | None = None,
    feature: str = "image_gen",
    **kwargs,
) -> discord.File | None:
    """Generate or edit an image via Pollinations.ai or Vertex AI Nano Banana."""
    entry = catalog.resolve_image_entry(model)
    canonical_model = entry["id"]

    if entry.get("access_tier") not in ("free", "external"):
        user_allowed, q_status = await compute_quota.can_use_metered(user_id)
        if not user_allowed:
            print(
                f"[ImageGen] User {user_id} exhausted {q_status.get('limiting_window')} "
                f"compute quota for {canonical_model}; falling back to free Pollinations model."
            )
            entry = catalog.resolve_image_entry(DEFAULT_IMAGE_MODEL)
            canonical_model = entry["id"]

    if entry.get("provider") == "vertex":
        if await usage_tracker.is_vertex_capped():
            print(
                f"[ImageGen] Vertex monthly cap reached for {canonical_model}; "
                "falling back to free Pollinations image model."
            )
            entry = catalog.resolve_image_entry(DEFAULT_IMAGE_MODEL)
            canonical_model = entry["id"]
        else:
            return await _generate_vertex_image(
                prompt,
                entry,
                reference_image_url=kwargs.get("image"),
                aspect_ratio=kwargs.get("aspect_ratio"),
                user_id=user_id,
                feature=feature,
            )

    encoded_prompt = urllib.parse.quote(prompt)
    base_url = PROVIDERS["pollinations"]["image_url"]
    api_key = PROVIDERS["pollinations"]["api_key"]

    url = f"{base_url}/{encoded_prompt}"

    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    params = {
        "model": canonical_model,
        "width": str(width),
        "height": str(height),
        "seed": str(kwargs.get("seed", -1)),
    }

    if kwargs.get("enhance"):
        params["enhance"] = "true"
    if kwargs.get("transparent"):
        params["transparent"] = "true"
    if kwargs.get("safe"):
        params["safe"] = str(kwargs["safe"]).lower()
    if kwargs.get("image"):
        params["image"] = kwargs["image"]

    start_ts = time.perf_counter()
    session = await get_session()
    async with session.get(
        url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=120)
    ) as response:
        elapsed_ms = (time.perf_counter() - start_ts) * 1000.0
        if response.status == 200:
            data = await _read_bounded(response, MAX_IMAGE_BYTES)
            if data is None:
                print("[ImageGen] Response exceeded maximum allowed size (10 MB)")
                await usage_tracker.record(
                    feature=feature,
                    provider="pollinations",
                    model_id=canonical_model,
                    user_id=user_id,
                    units=1.0,
                    modality="image",
                    latency_ms=elapsed_ms,
                    status="error",
                    error_code="SIZE_EXCEEDED",
                    entry=entry,
                )
                return None

            image_binary = io.BytesIO(data)
            image_binary.seek(0)

            content_type = response.headers.get("Content-Type", "")
            ext = "jpg" if "jpeg" in content_type else "png"

            await usage_tracker.record(
                feature=feature,
                provider="pollinations",
                model_id=canonical_model,
                user_id=user_id,
                units=1.0,
                modality="image",
                latency_ms=elapsed_ms,
                status="ok",
                entry=entry,
            )
            print(f"[ImageGen] ({canonical_model}) {prompt}")
            return discord.File(fp=image_binary, filename=f"gen_{int(time.time())}.{ext}")

        await usage_tracker.record(
            feature=feature,
            provider="pollinations",
            model_id=canonical_model,
            user_id=user_id,
            units=0.0,
            modality="image",
            latency_ms=elapsed_ms,
            status="error",
            error_code=f"HTTP_{response.status}",
            entry=entry,
        )
        print(f"[ImageGen] Failed with {response.status} for {canonical_model}")
        return None
