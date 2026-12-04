import io
import time
import urllib.parse

import aiohttp
import discord

from systems.ai.catalog import DEFAULT_IMAGE_MODEL, catalog
from systems.ai.providers import PROVIDERS, get_session
from systems.ai.usage import usage_tracker

MAX_IMAGE_BYTES = 10 * 1024 * 1024


async def _read_bounded(response: aiohttp.ClientResponse, max_bytes: int) -> bytes | None:
    if getattr(response, "content_length", None) and response.content_length > max_bytes:
        return None
    content = getattr(response, "content", None)
    if content is not None and hasattr(content, "read"):
        data = await content.read(max_bytes + 1)
    else:
        data = await response.read()
    if len(data) > max_bytes:
        return None
    return data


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
    """Generate an image via Pollinations.ai using only budget-approved official models."""
    entry = catalog.resolve_image_entry(model)
    canonical_model = entry["id"]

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
