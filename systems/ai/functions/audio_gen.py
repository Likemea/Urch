import io
import time

import aiohttp
import discord

from systems.ai.catalog import DEFAULT_TTS_MODEL, catalog
from systems.ai.providers import PROVIDERS, get_session
from systems.ai.usage import usage_tracker

TTS_API_URL = "https://gen.pollinations.ai/v1/audio/speech"
DEFAULT_VOICE = "nova"
DEFAULT_MODEL = DEFAULT_TTS_MODEL
MAX_AUDIO_BYTES = 15 * 1024 * 1024


async def _read_bounded(response: aiohttp.ClientResponse, max_bytes: int) -> bytes | None:
    if getattr(response, "content_length", None) and response.content_length > max_bytes:
        return None
    content = getattr(response, "content", None)
    # StreamReader.read(n) returns a single chunk instead of reading to EOF, truncating larger audio.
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


async def generate_audio(
    input_text: str,
    voice: str = DEFAULT_VOICE,
    speed: float = 1.0,
    model: str = DEFAULT_MODEL,
    *,
    user_id: str | None = None,
    feature: str = "audio_gen",
) -> discord.File | None:
    """Generate speech audio via Pollinations TTS using budget-approved official models."""
    entry = catalog.resolve_tts_entry(model)
    canonical_model = entry["id"]

    api_key = PROVIDERS.get("pollinations", {}).get("api_key")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        speed = float(speed)
    except (ValueError, TypeError):
        speed = 1.0
    speed = max(0.25, min(4.0, speed))

    if len(input_text) > 500:
        input_text = input_text[:500]

    payload = {
        "model": canonical_model,
        "input": input_text,
        "voice": voice or DEFAULT_VOICE,
        "speed": speed,
    }

    start_ts = time.perf_counter()
    session = await get_session()
    try:
        async with session.post(
            TTS_API_URL,
            headers=headers,
            json=payload,
            timeout=aiohttp.ClientTimeout(total=60),
        ) as response:
            elapsed_ms = (time.perf_counter() - start_ts) * 1000.0
            if response.status == 200:
                data = await _read_bounded(response, MAX_AUDIO_BYTES)
                if data is None:
                    print("[AudioGen] Response exceeded maximum allowed size (15 MB)")
                    await usage_tracker.record(
                        feature=feature,
                        provider="pollinations",
                        model_id=canonical_model,
                        user_id=user_id,
                        units=float(len(input_text)),
                        modality="tts",
                        latency_ms=elapsed_ms,
                        status="error",
                        error_code="SIZE_EXCEEDED",
                        entry=entry,
                    )
                    return None
                audio_binary = io.BytesIO(data)
                audio_binary.seek(0)

                content_type = response.headers.get("Content-Type", "")
                ext = "mp3"
                if "wav" in content_type:
                    ext = "wav"
                elif "ogg" in content_type:
                    ext = "ogg"
                elif "aac" in content_type:
                    ext = "aac"
                elif "flac" in content_type:
                    ext = "flac"

                await usage_tracker.record(
                    feature=feature,
                    provider="pollinations",
                    model_id=canonical_model,
                    user_id=user_id,
                    units=float(len(input_text)),
                    modality="tts",
                    latency_ms=elapsed_ms,
                    status="ok",
                    entry=entry,
                )
                return discord.File(fp=audio_binary, filename=f"tts_{int(time.time())}.{ext}")

            err_text = await response.text()
            await usage_tracker.record(
                feature=feature,
                provider="pollinations",
                model_id=canonical_model,
                user_id=user_id,
                units=0.0,
                modality="tts",
                latency_ms=elapsed_ms,
                status="error",
                error_code=f"HTTP_{response.status}",
                entry=entry,
            )
            print(f"[AudioGen] Failed with status {response.status}: {err_text}")
            return None
    except (TimeoutError, aiohttp.ClientError) as e:
        await usage_tracker.record(
            feature=feature,
            provider="pollinations",
            model_id=canonical_model,
            user_id=user_id,
            units=0.0,
            modality="tts",
            latency_ms=(time.perf_counter() - start_ts) * 1000.0,
            status="error",
            error_code=type(e).__name__,
            entry=entry,
        )
        print(f"[AudioGen] Request failed: {e!r}")
        return None
