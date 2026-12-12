# systems/ai/catalog.py
"""
Live Pollinations.ai model catalog with strict official FREE/QUEST budget filtering,
canonical + alias + legacy resolution, and health-aware fallback selection.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import aiohttp

POLLINATIONS_MODELS_URL = "https://gen.pollinations.ai/models"

# Budget ceilings (1 Pollen == $1 USD). Strictly FREE and QUEST (paid_only=False) official models.
MAX_TEXT_COST_PER_M_TOKENS = 5.0
MAX_TEXT_TOKEN_RATE = MAX_TEXT_COST_PER_M_TOKENS / 1_000_000.0
MAX_IMAGE_COST_USD = 0.0055
NON_FLAT_IMAGE_TOKEN_ESTIMATE = 1024.0
MAX_AUDIO_STT_COST_PER_HOUR = 0.50
MAX_AUDIO_TTS_COST_PER_1K_CHARS = 0.20

EXCLUDED_CATEGORIES = frozenset({"video", "3d", "realtime"})
DEFAULT_IMAGE_MODEL = "moss-image"
DEFAULT_TTS_MODEL = "openai/tts-1"
FALLBACK_MODEL_KEY = "nemotron-3.5-lightning"

# Curated community QUEST models filling gaps where official equivalents are PAID-only or absent.
ALLOWED_COMMUNITY_MODELS: frozenset[str] = frozenset(
    {
        "community/YoannDev90/qwen3.7-flash",
        "community/Saauf/nemotron-3.5-super-vl",
        "community/Saauf/laguna-xs-2.1",
        "community/Saauf/minimax-m3.1-flash",
    }
)

# Legacy Urch keys / renamed Pollinations aliases -> canonical model IDs.
LEGACY_TEXT_MODEL_MAP: dict[str, str] = {
    "llama3.1-8b": "nvidia/nemotron-3.5-lightning",
    "community/ZapGaming/llama3.1-8b-xturbo": "nvidia/nemotron-3.5-lightning",
    "gpt-6-luna": "openai/gpt-6-luna",
    "gpt-5.4-nano": "openai/gpt-5.4-nano",
    "openai": "openai/gpt-5.4-nano",
    "nemotron-3.5-lightning": "nvidia/nemotron-3.5-lightning",
    "glm-5.3-flash": "z-ai/glm-5.3-flash",
    "deepseek-v4.1-flash": "deepseek/deepseek-v4.1-flash",
    "grok": "x-ai/grok-4.3",
    "community/voodoohop/airforce-grok-4-fast": "x-ai/grok-4.3",
    "gpt-4o": "openai/gpt-5.4-nano",
    "community/AkshayCoder48/gpt-4o-latest": "openai/gpt-5.4-nano",
    "deepseek-v3": "deepseek/deepseek-v4.1-flash",
    "community/AkshayCoder48/deepseek-v3": "deepseek/deepseek-v4.1-flash",
    "gemini-2.5-flash": "google/gemini-3.5-flash",
    "gemini-2.5-pro": "google/gemini-3.1-pro-preview",
    "community/AkshayCoder48/gemini-2.5-flash": "openai/gpt-6-luna",
    "step-3.7-flash": "community/Saauf/minimax-m3.1-flash",
    "community/AkshayCoder48/step-3.7-flash": "community/Saauf/minimax-m3.1-flash",
    "muse-glimmer": "meta/muse-spark-open",
    "vendouple/muse-glimmer-30b:free": "meta/muse-spark-open",
    "ministral-3-14b": "mistralai/mistral-large-3",
    "mikl-shortcuts/ministral-3": "mistralai/mistral-large-3",
    "laguna-s2.1": "openai/gpt-6-luna",
    "YoannDev90/poolside-laguna-s-2.1:free": "openai/gpt-6-luna",
}

LEGACY_IMAGE_MODEL_MAP: dict[str, str] = {
    "moss": "openmoss/moss-image",
    "moss-image": "openmoss/moss-image",
    "dreamshaper": "tongyi-mai/z-image-turbo",
    "zimage": "tongyi-mai/z-image-turbo",
    "flux": "black-forest-labs/flux.1-schnell",
    "klein": "black-forest-labs/flux.2-klein-4b",
    "kontext": "black-forest-labs/flux.2-klein-4b",
    "gptimage": "tongyi-mai/z-image-turbo",
    "gpt-image-2": "tongyi-mai/z-image-turbo",
}

# Preferred stable short keys for known official Pollinations models (backward compatibility + clean UX).
PREFERRED_SHORT_KEYS: dict[str, str] = {
    "nvidia/nemotron-3.5-lightning": "nemotron-3.5-lightning",
    "openai/gpt-5-nano": "gpt-5-nano",
    "openai/gpt-5.4-nano": "gpt-5.4-nano",
    "openai/gpt-5.4-mini": "gpt-5.4-mini",
    "openai/gpt-5.6-luna": "gpt-5.6-luna",
    "openai/gpt-6-luna": "gpt-6-luna",
    "openai/gpt-6.1-terra": "gpt-6.1-terra",
    "tencent/hy4-flash": "hy4-flash",
    "minimax/minimax-m3.1-flash": "minimax-m3.1-flash",
    "minimax/minimax-m3": "minimax-m3",
    "deepseek/deepseek-v4.1-flash": "deepseek-v4.1-flash",
    "deepseek/deepseek-v4-flash": "deepseek-v4-flash",
    "z-ai/glm-5.3-flash": "glm-5.3-flash",
    "z-ai/glm-5.3": "glm-5.3",
    "mistralai/mistral-large-3": "mistral-large-3",
    "mistralai/mistral-large-4": "mistral-large-4",
    "meta/llama-3.3-70b-instruct": "llama-3.3-70b",
    "meta/muse-spark-open": "muse-spark-open",
    "x-ai/grok-4.3": "grok-4.3",
    "x-ai/grok-4.20": "grok-4.20",
    "x-ai/grok-4.6": "grok-4.6",
    "moonshotai/kimi-k2.6": "kimi-k2.6",
    "nvidia/nemotron-3-ultra": "nemotron-3-ultra",
    # Curated community QUEST short keys
    "community/YoannDev90/qwen3.7-flash": "qwen3.7-flash",
    "community/Saauf/nemotron-3.5-super-vl": "nemotron-3.5-super-vl",
    "community/Saauf/laguna-xs-2.1": "laguna-xs-2.1",
    "community/Saauf/minimax-m3.1-flash": "minimax-m3.1-flash",
    # Image short keys
    "openmoss/moss-image": "moss-image",
    "tongyi-mai/z-image-turbo": "zimage",
    "black-forest-labs/flux.1-schnell": "flux",
    "black-forest-labs/flux.2-klein-4b": "klein",
}

STATIC_EXTERNAL_TEXT_MODELS: dict[str, dict[str, Any]] = {
    # ── Groq ─────────────────────────────────────────────────────────────────
    "gpt-oss-20b": {
        "id": "openai/gpt-oss-20b",
        "disp": "GPT OSS 20B",
        "provider": "groq",
        "access_tier": "external",
        "vision": False,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": True,
        "pricing": {},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Low-Medium weight. Chain-of-Thought reasoning, good for multi-step tasks and tools.",
    },
    "gpt-oss-120b": {
        "id": "openai/gpt-oss-120b",
        "disp": "GPT OSS 120B",
        "provider": "groq",
        "access_tier": "external",
        "vision": False,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": True,
        "pricing": {},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Medium-High weight. Extended CoT and native tool calling for complex agentic work.",
    },
    "qwen3.8-27b": {
        "id": "qwen/qwen3.8-27b",
        "disp": "Qwen3.8 27B",
        "provider": "groq",
        "access_tier": "external",
        "vision": True,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": True,
        "pricing": {},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Medium-High weight. Fast versatile vision + reasoning + tool-calling model.",
    },
    # ── Google AI Studio ──────────────────────────────────────────────────────
    "gemma-4-26b-a4b-it": {
        "id": "gemma-4-26b-a4b-it",
        "disp": "Gemma 4 26B A4B IT",
        "provider": "google",
        "access_tier": "external",
        "vision": True,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": True,
        "pricing": {},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Low weight. MoE reasoning model with vision and tools.",
    },
    "gemma-4-31b-it": {
        "id": "gemma-4-31b-it",
        "disp": "Gemma 4 31B IT",
        "provider": "google",
        "access_tier": "external",
        "vision": True,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": True,
        "pricing": {},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Low weight. Dense long-context model with vision, reasoning, and tools.",
    },
    "gemini-3.5-flash-lite": {
        "id": "gemini-3.5-flash-lite",
        "disp": "Gemini 3.5 Flash Lite",
        "provider": "google",
        "access_tier": "external",
        "vision": True,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": True,
        "pricing": {},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Low-medium weight. Ultra-fast agentic model with vision, reasoning, and tools.",
    },
    "gemini-3.8-flash": {
        "id": "gemini-3.8-flash",
        "disp": "Gemini 3.8 Flash",
        "provider": "google",
        "access_tier": "external",
        "vision": True,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": True,
        "pricing": {},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "High weight. Frontier reasoning, coding, vision, and agentic tool use.",
    },
    # ── Google Cloud Agent Platform (Vertex AI) ───────────────────────────────
    "gemini-3-flash": {
        "id": "google/gemini-3-flash-preview",
        "disp": "Gemini 3 Flash",
        "provider": "vertex",
        "access_tier": "vertex",
        "vision": True,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": False,
        "pricing": {
            "promptTextTokens": 0.50 / 1_000_000.0,
            "promptCachedTokens": 0.05 / 1_000_000.0,
            "completionTextTokens": 3.00 / 1_000_000.0,
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Agent Platform serverless model. Fast Gemini 3 Flash with vision, reasoning, and tools.",
    },
    "gemini-3.5-flash": {
        "id": "google/gemini-3.5-flash",
        "disp": "Gemini 3.5 Flash",
        "provider": "vertex",
        "access_tier": "vertex",
        "vision": True,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": False,
        "pricing": {
            "promptTextTokens": 0.50 / 1_000_000.0,
            "promptCachedTokens": 0.05 / 1_000_000.0,
            "completionTextTokens": 3.00 / 1_000_000.0,
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Agent Platform serverless model. Fast vision, reasoning, and tool calling.",
    },
    "gemini-3.1-pro": {
        "id": "google/gemini-3.1-pro-preview",
        "disp": "Gemini 3.1 Pro",
        "provider": "vertex",
        "access_tier": "vertex",
        "vision": True,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": False,
        "pricing": {
            "promptTextTokens": 2.00 / 1_000_000.0,
            "promptCachedTokens": 0.20 / 1_000_000.0,
            "completionTextTokens": 12.00 / 1_000_000.0,
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Agent Platform serverless model. High-depth reasoning, coding, vision, and tools.",
    },
    "glm-5.2": {
        "id": "zai-org/glm-5.2-maas",
        "disp": "GLM 5.2",
        "provider": "vertex",
        "access_tier": "vertex",
        "vision": False,
        "reasoning_effort": True,
        "tools": True,
        "response_format": True,
        "routable": False,
        "pricing": {
            "promptTextTokens": 0.60 / 1_000_000.0,
            "promptCachedTokens": 0.10 / 1_000_000.0,
            "completionTextTokens": 2.20 / 1_000_000.0,
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Agent Platform MaaS model. Long-context coding and agentic tool calling.",
    },
    "muse-ember-1.1": {
        "id": "muse-ember-1.1",
        "disp": "Muse Ember 1.1",
        "provider": "vertex_meta",
        "access_tier": "vertex",
        "vision": True,
        "reasoning_effort": True,
        "tools": True,
        "response_format": False,
        "routable": False,
        "pricing": {
            "promptTextTokens": 0.07 / 1_000_000.0,
            "promptCachedTokens": 0.002 / 1_000_000.0,
            "completionTextTokens": 0.35 / 1_000_000.0,
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
        "router_info": "Agent Platform Meta Muse Ember 1.1. Fast reasoning, vision, and tool calling.",
    },
}

STATIC_VERTEX_IMAGE_MODELS: dict[str, dict[str, Any]] = {
    "nano-banana-2-lite": {
        "id": "gemini-3.1-flash-lite-image",
        "disp": "Nano Banana 2 Lite",
        "provider": "vertex",
        "access_tier": "vertex",
        "category": "image",
        "flat_rate": True,
        "pricing": {"completionImageTokens": 0.030},
        "generation_defaults": {
            "imageConfig": {"imageSize": "1K"},
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
    },
    "nano-banana-2.1": {
        "id": "gemini-nano-banana-2.1",
        "disp": "Nano Banana 2.1",
        "provider": "vertex",
        "access_tier": "vertex",
        "category": "image",
        "flat_rate": True,
        "pricing": {"completionImageTokens": 0.034},
        "generation_defaults": {
            "imageConfig": {"imageSize": "1K"},
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
    },
    "nano-banana": {
        "id": "gemini-2.5-flash-image",
        "disp": "Nano Banana (2.5)",
        "provider": "vertex",
        "access_tier": "vertex",
        "category": "image",
        "flat_rate": True,
        "pricing": {"completionImageTokens": 0.039},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
    },
    "nano-banana-2": {
        "id": "gemini-3.1-flash-image",
        "disp": "Nano Banana 2",
        "provider": "vertex",
        "access_tier": "vertex",
        "category": "image",
        "flat_rate": True,
        "pricing": {"completionImageTokens": 0.045},
        "generation_defaults": {
            "imageConfig": {"imageSize": "512"},
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
    },
    "nano-banana-3": {
        "id": "gemini-nano-banana-3",
        "disp": "Nano Banana 3",
        "provider": "vertex",
        "access_tier": "vertex",
        "category": "image",
        "flat_rate": True,
        "pricing": {"completionImageTokens": 0.050},
        "generation_defaults": {
            "imageConfig": {"imageSize": "512x512"},
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 0},
    },
}

# Verified 2026 official Pollinations boot seed (used before first live sync or when offline).
SEED_POLLINATIONS_RAW: list[dict[str, Any]] = [
    {
        "name": "nvidia/nemotron-3.5-lightning",
        "aliases": ["nemotron-3.5-lightning"],
        "category": "text",
        "publisher": "NVIDIA",
        "community": False,
        "paid_only": False,
        "is_specialized": False,
        "title": "Nemotron 3.5 Lightning",
        "description": "Fast open-weight reasoning for high-volume chat, tool use, and structured output.",
        "input_modalities": ["text"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "stream",
            "tools",
            "tool_choice",
            "response_format",
            "temperature",
            "top_p",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.000000045",
            "promptCachedTokens": "0.0000000075",
            "completionTextTokens": "0.000000165",
        },
        "health": {"status": "healthy", "success_rate": 96.6, "requests": 59},
    },
    {
        "name": "openai/gpt-5-nano",
        "aliases": ["gpt-5-nano"],
        "category": "text",
        "publisher": "OpenAI",
        "community": False,
        "paid_only": False,
        "is_specialized": False,
        "title": "GPT-5 Nano",
        "description": "Ultra-low-cost OpenAI model for everyday chat, vision, and tools.",
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "stream",
            "tools",
            "tool_choice",
            "response_format",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000000375",
            "promptCachedTokens": "0.00000000375",
            "completionTextTokens": "0.0000003",
        },
        "health": {"status": "healthy", "success_rate": 98.1, "requests": 1000},
    },
    {
        "name": "openai/gpt-6-luna",
        "aliases": ["gpt-6-luna"],
        "category": "text",
        "publisher": "OpenAI",
        "community": False,
        "paid_only": False,
        "is_specialized": False,
        "title": "GPT-6 Luna",
        "description": "Fast, low-cost well-rounded model with vision, reasoning, and tools.",
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "stream",
            "tools",
            "tool_choice",
            "response_format",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.000000075",
            "promptCachedTokens": "0.0000000075",
            "completionTextTokens": "0.000000375",
        },
        "health": {"status": "healthy", "success_rate": 99.1, "requests": 5000},
    },
    {
        "name": "openai/gpt-5.4-nano",
        "aliases": ["gpt-5.4-nano", "openai"],
        "category": "text",
        "publisher": "OpenAI",
        "community": False,
        "paid_only": False,
        "is_specialized": False,
        "title": "GPT-5.4 Nano",
        "description": "Quick, reliable low-cost answers for text and images with tools.",
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "stream",
            "tools",
            "tool_choice",
            "response_format",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.00000015",
            "promptCachedTokens": "0.000000015",
            "completionTextTokens": "0.0000009375",
        },
        "health": {"status": "healthy", "success_rate": 99.1, "requests": 53000},
    },
    {
        "name": "z-ai/glm-5.3-flash",
        "aliases": ["glm-5.3-flash"],
        "category": "text",
        "publisher": "Z.ai",
        "community": False,
        "paid_only": False,
        "is_specialized": False,
        "title": "GLM-5.3-Flash",
        "description": "Lightweight flagship for coding, vision, and agentic tool use.",
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "stream",
            "tools",
            "tool_choice",
            "response_format",
            "temperature",
            "top_p",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.00000015",
            "promptCachedTokens": "0.00000003",
            "completionTextTokens": "0.0000005",
        },
        "health": {"status": "healthy", "success_rate": 98.5, "requests": 2500},
    },
    {
        "name": "deepseek/deepseek-v4.1-flash",
        "aliases": ["deepseek-v4.1-flash"],
        "category": "text",
        "publisher": "DeepSeek",
        "community": False,
        "paid_only": False,
        "is_specialized": False,
        "title": "DeepSeek V4.1 Flash",
        "description": "Strong reasoning, coding, vision, and tool calling at low cost.",
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "stream",
            "tools",
            "tool_choice",
            "response_format",
            "temperature",
            "top_p",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.00000015",
            "promptCachedTokens": "0.000000003",
            "completionTextTokens": "0.0000006",
        },
        "health": {"status": "healthy", "success_rate": 98.4, "requests": 7800},
    },
    {
        "name": "openai/gpt-5.4-mini",
        "aliases": ["gpt-5.4-mini"],
        "category": "text",
        "publisher": "OpenAI",
        "community": False,
        "paid_only": False,
        "is_specialized": False,
        "title": "GPT-5.4 Mini",
        "description": "Mid-weight OpenAI reasoning model with strong coding and vision.",
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "stream",
            "tools",
            "tool_choice",
            "response_format",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000005625",
            "promptCachedTokens": "0.00000005625",
            "completionTextTokens": "0.000003375",
        },
        "health": {"status": "healthy", "success_rate": 99.1, "requests": 1000},
    },
    {
        "name": "x-ai/grok-4.3",
        "aliases": ["grok-4.3"],
        "category": "text",
        "publisher": "xAI",
        "community": False,
        "paid_only": False,
        "is_specialized": False,
        "title": "Grok 4.3",
        "description": "Creative, low-refusal conversational model with vision and tools.",
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "stream",
            "tools",
            "tool_choice",
            "response_format",
            "temperature",
            "top_p",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000009375",
            "promptCachedTokens": "0.00000015",
            "completionTextTokens": "0.000001875",
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 200},
    },
    # Curated community QUEST text models (allowlisted in ALLOWED_COMMUNITY_MODELS)
    {
        "name": "community/YoannDev90/qwen3.7-flash",
        "aliases": ["YoannDev90/qwen3.7-flash"],
        "category": "text",
        "publisher": "YoannDev90",
        "community": True,
        "paid_only": False,
        "is_specialized": False,
        "title": "Qwen 3.7 Flash",
        "description": "Fast 1M-context multimodal reasoning model with vision and tool calling.",
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "tools",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000001",
            "promptCachedTokens": "0.00000002",
            "completionTextTokens": "0.0000004",
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 50},
    },
    {
        "name": "community/Saauf/nemotron-3.5-super-vl",
        "aliases": ["Saauf/nemotron-3.5-super-vl"],
        "category": "text",
        "publisher": "Saauf",
        "community": True,
        "paid_only": False,
        "is_specialized": False,
        "title": "Nemotron 3.5 Super VL",
        "description": "1M-context vision-language reasoning model with tool calling.",
        "input_modalities": ["text", "image", "video"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "tools",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000005",
            "promptCachedTokens": "0.0000003",
            "completionTextTokens": "0.0000009",
        },
        "health": {"status": "healthy", "success_rate": 96.0, "requests": 50},
    },
    {
        "name": "community/Saauf/laguna-xs-2.1",
        "aliases": ["Saauf/laguna-xs-2.1"],
        "category": "text",
        "publisher": "Saauf",
        "community": True,
        "paid_only": False,
        "is_specialized": False,
        "title": "Laguna XS 2.1",
        "description": "Poolside's small, fast Laguna coding model with tool calling.",
        "input_modalities": ["text"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": False,
        "supported_parameters": ["max_tokens", "max_completion_tokens", "tools"],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000004",
            "promptCachedTokens": "0.0000002",
            "completionTextTokens": "0.0000009",
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 50},
    },
    {
        "name": "community/Saauf/minimax-m3.1-flash",
        "aliases": ["Saauf/minimax-m3.1-flash"],
        "category": "text",
        "publisher": "Saauf",
        "community": True,
        "paid_only": False,
        "is_specialized": False,
        "title": "MiniMax M3.1 Flash",
        "description": "1M-context multimodal reasoning model with vision and tool calling.",
        "input_modalities": ["text", "image", "video"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": [
            "max_tokens",
            "max_completion_tokens",
            "tools",
            "reasoning_effort",
        ],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000004",
            "promptCachedTokens": "0.0000002",
            "completionTextTokens": "0.0000006",
        },
        "health": {"status": "healthy", "success_rate": 98.0, "requests": 50},
    },
    # Curated community QUEST text models (allowlisted in ALLOWED_COMMUNITY_MODELS)
    {
        "name": "community/YoannDev90/qwen3.7-flash",
        "aliases": ["YoannDev90/qwen3.7-flash"],
        "category": "text",
        "publisher": "YoannDev90",
        "community": True,
        "paid_only": False,
        "is_specialized": False,
        "title": "Qwen 3.7 Flash",
        "description": "Fast 1M-context multimodal reasoning model with vision and tool calling.",
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": ["max_tokens", "max_completion_tokens", "tools", "reasoning_effort"],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000001",
            "promptCachedTokens": "0.00000002",
            "completionTextTokens": "0.0000004",
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 50},
    },
    {
        "name": "community/Saauf/nemotron-3.5-super-vl",
        "aliases": ["Saauf/nemotron-3.5-super-vl"],
        "category": "text",
        "publisher": "Saauf",
        "community": True,
        "paid_only": False,
        "is_specialized": False,
        "title": "Nemotron 3.5 Super VL",
        "description": "1M-context vision-language reasoning model with tool calling.",
        "input_modalities": ["text", "image", "video"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": ["max_tokens", "max_completion_tokens", "tools", "reasoning_effort"],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000005",
            "promptCachedTokens": "0.0000003",
            "completionTextTokens": "0.0000009",
        },
        "health": {"status": "healthy", "success_rate": 96.0, "requests": 50},
    },
    {
        "name": "community/Saauf/laguna-xs-2.1",
        "aliases": ["Saauf/laguna-xs-2.1"],
        "category": "text",
        "publisher": "Saauf",
        "community": True,
        "paid_only": False,
        "is_specialized": False,
        "title": "Laguna XS 2.1",
        "description": "Poolside's small, fast Laguna coding model with tool calling.",
        "input_modalities": ["text"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": False,
        "supported_parameters": ["max_tokens", "max_completion_tokens", "tools"],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000004",
            "promptCachedTokens": "0.0000002",
            "completionTextTokens": "0.0000009",
        },
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 50},
    },
    {
        "name": "community/Saauf/minimax-m3.1-flash",
        "aliases": ["Saauf/minimax-m3.1-flash"],
        "category": "text",
        "publisher": "Saauf",
        "community": True,
        "paid_only": False,
        "is_specialized": False,
        "title": "MiniMax M3.1 Flash",
        "description": "1M-context multimodal reasoning model with vision and tool calling.",
        "input_modalities": ["text", "image", "video"],
        "output_modalities": ["text"],
        "tools": True,
        "reasoning": True,
        "supported_parameters": ["max_tokens", "max_completion_tokens", "tools", "reasoning_effort"],
        "pricing": {
            "currency": "pollen",
            "promptTextTokens": "0.0000004",
            "promptCachedTokens": "0.0000002",
            "completionTextTokens": "0.0000006",
        },
        "health": {"status": "healthy", "success_rate": 98.0, "requests": 50},
    },
    # Safety specialized model (truly FREE)
    {
        "name": "qwen/qwen3guard-gen-8b",
        "aliases": ["qwen-safety"],
        "category": "text",
        "publisher": "Qwen",
        "community": False,
        "paid_only": False,
        "is_specialized": True,
        "title": "Qwen3Guard 8B",
        "description": "Free specialized safety moderation model.",
        "input_modalities": ["text"],
        "output_modalities": ["text"],
        "tools": False,
        "reasoning": False,
        "supported_parameters": ["max_tokens", "max_completion_tokens", "temperature"],
        "pricing": {"currency": "pollen"},
        "health": {"status": "healthy", "success_rate": 99.3, "requests": 1189},
    },
    # Image models (<= $0.005/image)
    {
        "name": "openmoss/moss-image",
        "aliases": [],
        "category": "image",
        "publisher": "OpenMOSS",
        "community": False,
        "paid_only": False,
        "flat_rate": True,
        "title": "MOSS Image",
        "description": "Generate detailed native-resolution images with strong text rendering from a text prompt.",
        "input_modalities": ["text"],
        "output_modalities": ["image"],
        "supported_endpoints": [
            "/v1/images/generations",
            "/image/{prompt}",
            "/v1/responses",
            "/v1/chat/completions",
        ],
        "pricing": {"currency": "pollen", "completionImageTokens": "0.004"},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 430},
    },
    {
        "name": "tongyi-mai/z-image-turbo",
        "aliases": ["zimage"],
        "category": "image",
        "publisher": "Tongyi MAI",
        "community": False,
        "paid_only": False,
        "flat_rate": True,
        "title": "Z-Image Turbo",
        "description": "Fast, versatile image generation ($0.004/img).",
        "input_modalities": ["text"],
        "output_modalities": ["image"],
        "pricing": {"currency": "pollen", "completionImageTokens": "0.004"},
        "health": {"status": "healthy", "success_rate": 98.8, "requests": 9500},
    },
    {
        "name": "black-forest-labs/flux.1-schnell",
        "aliases": ["flux"],
        "category": "image",
        "publisher": "Black Forest Labs",
        "community": False,
        "paid_only": False,
        "flat_rate": True,
        "title": "FLUX.1 Schnell",
        "description": "Ultra-fast low-cost image generation ($0.002/img).",
        "input_modalities": ["text"],
        "output_modalities": ["image"],
        "pricing": {"currency": "pollen", "completionImageTokens": "0.002"},
        "health": {"status": "healthy", "success_rate": 98.7, "requests": 18800},
    },
    {
        "name": "black-forest-labs/flux.2-klein-4b",
        "aliases": ["klein"],
        "category": "image",
        "publisher": "Black Forest Labs",
        "community": False,
        "paid_only": False,
        "flat_rate": True,
        "title": "FLUX.2 Klein 4B",
        "description": "Clean minimalist aesthetic with reference image support ($0.005/img).",
        "input_modalities": ["text", "image"],
        "output_modalities": ["image"],
        "pricing": {"currency": "pollen", "completionImageTokens": "0.005"},
        "health": {"status": "healthy", "success_rate": 97.1, "requests": 5300},
    },
    # Audio models (TTS <= $0.20/1K chars, STT <= $0.50/hr)
    {
        "name": "openai/tts-1",
        "aliases": ["tts-1"],
        "category": "audio",
        "publisher": "OpenAI",
        "community": False,
        "paid_only": False,
        "title": "TTS-1",
        "description": "Standard low-latency text-to-speech.",
        "input_modalities": ["text"],
        "output_modalities": ["audio"],
        "pricing": {"currency": "pollen", "completionAudioTokens": "0.000015"},
        "health": {"status": "healthy", "success_rate": 98.9, "requests": 500},
    },
    {
        "name": "microsoft/mai-voice-2.1-flash",
        "aliases": [],
        "category": "audio",
        "publisher": "Microsoft",
        "community": False,
        "paid_only": False,
        "title": "MAI-Voice-2.1 Flash",
        "description": "Fast, economical Microsoft text-to-speech.",
        "input_modalities": ["text"],
        "output_modalities": ["audio"],
        "pricing": {"currency": "pollen", "completionAudioTokens": "0.00001125"},
        "health": {"status": "healthy", "success_rate": 96.8, "requests": 200},
    },
    {
        "name": "microsoft/mai-voice-2.1",
        "aliases": [],
        "category": "audio",
        "publisher": "Microsoft",
        "community": False,
        "paid_only": False,
        "title": "MAI-Voice-2.1",
        "description": "Expressive Microsoft text-to-speech.",
        "input_modalities": ["text"],
        "output_modalities": ["audio"],
        "pricing": {"currency": "pollen", "completionAudioTokens": "0.0000165"},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 100},
    },
    {
        "name": "openai/tts-1-hd",
        "aliases": ["tts-1-hd"],
        "category": "audio",
        "publisher": "OpenAI",
        "community": False,
        "paid_only": False,
        "title": "TTS-1 HD",
        "description": "Higher-fidelity OpenAI text-to-speech.",
        "input_modalities": ["text"],
        "output_modalities": ["audio"],
        "pricing": {"currency": "pollen", "completionAudioTokens": "0.0000363"},
        "health": {"status": "healthy", "success_rate": 98.5, "requests": 200},
    },
    {
        "name": "openai/whisper-large-v3",
        "aliases": ["whisper-large-v3"],
        "category": "audio",
        "publisher": "OpenAI",
        "community": False,
        "paid_only": False,
        "title": "Whisper Large V3",
        "description": "Speech-to-text transcription ($0.16/hr).",
        "input_modalities": ["audio"],
        "output_modalities": ["text"],
        "pricing": {"currency": "pollen", "promptAudioSeconds": "0.000045277778"},
        "health": {"status": "healthy", "success_rate": 95.9, "requests": 300},
    },
    {
        "name": "openai/gpt-transcribe",
        "aliases": [],
        "category": "audio",
        "publisher": "OpenAI",
        "community": False,
        "paid_only": False,
        "title": "GPT Transcribe",
        "description": "Speech-to-text transcription ($0.20/hr).",
        "input_modalities": ["audio"],
        "output_modalities": ["text"],
        "pricing": {"currency": "pollen", "promptAudioSeconds": "0.00005625"},
        "health": {"status": "healthy", "success_rate": 97.0, "requests": 150},
    },
    # Decision models (FREE prioritized first, then ultra-cheap QUEST)
    {
        "name": "respan/span-01-lite",
        "aliases": [],
        "category": "decision",
        "publisher": "Respan",
        "community": False,
        "paid_only": False,
        "is_specialized": True,
        "title": "Span-01 Lite",
        "description": "Free calibrated decision model for choice, score, and yes/no routing.",
        "input_modalities": ["text"],
        "output_modalities": ["text"],
        "supported_endpoints": ["/alpha/decisions"],
        "pricing": {"currency": "pollen"},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 285},
    },
    {
        "name": "vllm-sr/d3",
        "aliases": [],
        "category": "decision",
        "publisher": "vLLM Semantic Router",
        "community": False,
        "paid_only": False,
        "is_specialized": True,
        "title": "D3",
        "description": "Free semantic router decision model.",
        "input_modalities": ["text"],
        "output_modalities": ["text"],
        "supported_endpoints": ["/alpha/decisions"],
        "pricing": {"currency": "pollen"},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 45},
    },
    {
        "name": "microsoft/microsoft-decision-1.1",
        "aliases": [],
        "category": "decision",
        "publisher": "Microsoft",
        "community": False,
        "paid_only": False,
        "is_specialized": True,
        "title": "Microsoft-Decision-1.1",
        "description": "Ultra-low-cost calibrated routing decision model ($0.0315/1M tokens).",
        "input_modalities": ["text"],
        "output_modalities": ["text"],
        "supported_endpoints": ["/alpha/decisions"],
        "pricing": {"currency": "pollen", "promptTextTokens": "0.0000000315"},
        "health": {"status": "healthy", "success_rate": 100.0, "requests": 4},
    },
]


def _to_float(val: Any) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def classify_access_tier(raw: dict[str, Any]) -> str:
    """Return 'free', 'quest', or 'paid' from Pollinations metadata."""
    if raw.get("paid_only"):
        return "paid"
    pricing = raw.get("pricing") or {}
    has_nonzero_rate = any(_to_float(v) > 0.0 for k, v in pricing.items() if k != "currency")
    return "quest" if has_nonzero_rate else "free"


def is_model_within_budget(raw: dict[str, Any]) -> bool:
    """Enforce Urch's FREE+QUEST policy (official + allowlisted community) and cost ceilings."""
    if raw.get("community", False) and raw.get("name") not in ALLOWED_COMMUNITY_MODELS:
        return False
    if raw.get("paid_only", False):
        return False

    category = (raw.get("category") or "").lower()
    if category in EXCLUDED_CATEGORIES:
        return False

    pricing = raw.get("pricing") or {}

    if category == "text":
        prompt_rate = _to_float(pricing.get("promptTextTokens"))
        comp_rate = _to_float(pricing.get("completionTextTokens"))
        return prompt_rate <= MAX_TEXT_TOKEN_RATE and comp_rate <= MAX_TEXT_TOKEN_RATE

    if category == "image":
        comp_img = _to_float(pricing.get("completionImageTokens"))
        if raw.get("flat_rate", True):
            return comp_img <= MAX_IMAGE_COST_USD
        # Non-flat image models bill per image token (~1024 tokens per generated image).
        est_image_cost = comp_img * NON_FLAT_IMAGE_TOKEN_ESTIMATE
        return est_image_cost <= MAX_IMAGE_COST_USD

    if category == "audio":
        in_mods = raw.get("input_modalities") or []
        out_mods = raw.get("output_modalities") or []
        if "audio" in out_mods:
            tts_rate = _to_float(pricing.get("completionAudioTokens"))
            return (tts_rate * 1000.0) <= MAX_AUDIO_TTS_COST_PER_1K_CHARS
        if "audio" in in_mods and "text" in out_mods:
            stt_sec = _to_float(pricing.get("promptAudioSeconds"))
            return (stt_sec * 3600.0) <= MAX_AUDIO_STT_COST_PER_HOUR
        return False

    if category == "decision":
        prompt_rate = _to_float(pricing.get("promptTextTokens"))
        return prompt_rate <= MAX_TEXT_TOKEN_RATE

    return False


def is_model_healthy(entry: dict[str, Any]) -> bool:
    """Return False for models explicitly marked down or failing heavily in live telemetry."""
    health = entry.get("health") or {}
    status = str(health.get("status") or "unknown").lower()
    if status == "down":
        return False
    requests = int(health.get("requests") or 0)
    success_rate = health.get("success_rate")
    if requests >= 10 and success_rate is not None and _to_float(success_rate) < 80.0:
        return False
    return True


def compute_rate_limit_tier(entry: dict[str, Any]) -> str:
    """Map model pricing to 'light', 'medium', or 'heavy' rate-limit tier."""
    if entry.get("provider") != "pollinations":
        return entry.get("rate_tier", "medium")
    access = entry.get("access_tier", "quest")
    if access == "free":
        return "light"
    pricing = entry.get("pricing") or {}
    comp_per_m = _to_float(pricing.get("completionTextTokens")) * 1_000_000.0
    if comp_per_m <= 0.65:
        return "light"
    if comp_per_m <= 2.50:
        return "medium"
    return "heavy"


def _make_short_key(canonical_name: str, existing: dict[str, Any]) -> str:
    if canonical_name in PREFERRED_SHORT_KEYS:
        candidate = PREFERRED_SHORT_KEYS[canonical_name]
        if candidate not in existing:
            return candidate
    tail = canonical_name.split("/")[-1]
    if tail not in existing:
        return tail
    return canonical_name


def _build_router_info(raw: dict[str, Any], access_tier: str) -> str:
    pricing = raw.get("pricing") or {}
    comp_m = _to_float(pricing.get("completionTextTokens")) * 1_000_000.0
    if access_tier == "free":
        weight = "Free / ultra-light"
    elif comp_m <= 0.40:
        weight = "Ultra-low cost"
    elif comp_m <= 1.25:
        weight = "Low cost"
    elif comp_m <= 2.50:
        weight = "Medium cost"
    else:
        weight = "Higher cost"

    caps = []
    if "image" in (raw.get("input_modalities") or []):
        caps.append("vision")
    if raw.get("reasoning"):
        caps.append("reasoning")
    if raw.get("tools"):
        caps.append("tools")
    cap_str = f" ({', '.join(caps)})" if caps else ""
    desc = (raw.get("description") or "").strip()
    if len(desc) > 120:
        desc = desc[:117] + "..."
    return f"{weight}{cap_str}. {desc}" if desc else f"{weight}{cap_str}."


def _normalize_text_entry(raw: dict[str, Any]) -> dict[str, Any]:
    access_tier = classify_access_tier(raw)
    supported_params = list(raw.get("supported_parameters") or [])
    in_mods = list(raw.get("input_modalities") or ["text"])
    has_reasoning = bool(raw.get("reasoning"))
    has_tools = bool(raw.get("tools"))
    supports_resp_fmt = "response_format" in supported_params if supported_params else True
    reasoning_param = "reasoning_effort" in supported_params if supported_params else has_reasoning

    return {
        "id": raw["name"],
        "disp": raw.get("title") or raw["name"].split("/")[-1],
        "provider": "pollinations",
        "publisher": raw.get("publisher") or "",
        "access_tier": access_tier,
        "aliases": list(raw.get("aliases") or []),
        "vision": "image" in in_mods,
        "reasoning_effort": bool(reasoning_param),
        "tools": has_tools,
        "response_format": supports_resp_fmt,
        "supported_parameters": supported_params,
        "routable": True,
        "pricing": dict(raw.get("pricing") or {}),
        "health": dict(
            raw.get("health") or {"status": "unknown", "success_rate": None, "requests": 0}
        ),
        "context_length": raw.get("context_length"),
        "router_info": _build_router_info(raw, access_tier),
    }


def _normalize_media_entry(raw: dict[str, Any]) -> dict[str, Any]:
    access_tier = classify_access_tier(raw)
    in_mods = list(raw.get("input_modalities") or [])
    out_mods = list(raw.get("output_modalities") or [])
    return {
        "id": raw["name"],
        "disp": raw.get("title") or raw["name"].split("/")[-1],
        "provider": "pollinations",
        "publisher": raw.get("publisher") or "",
        "category": raw.get("category") or "",
        "access_tier": access_tier,
        "aliases": list(raw.get("aliases") or []),
        "input_modalities": in_mods,
        "output_modalities": out_mods,
        "flat_rate": bool(raw.get("flat_rate", True)),
        "pricing": dict(raw.get("pricing") or {}),
        "health": dict(
            raw.get("health") or {"status": "unknown", "success_rate": None, "requests": 0}
        ),
        "routable": raw["name"] == "openmoss/moss-image",
        "router_info": (raw.get("description") or "").strip() or raw.get("title") or raw["name"],
    }


class ModelCatalog:
    """Manages Urch's merged live Pollinations + static external model registries."""

    def __init__(self) -> None:
        self.models: dict[str, dict[str, Any]] = {}
        self.image_models: dict[str, dict[str, Any]] = {}
        self.audio_models: dict[str, dict[str, Any]] = {}
        self.decision_models: dict[str, dict[str, Any]] = {}
        self.safety_models: dict[str, dict[str, Any]] = {}

        self._text_lookup: dict[str, str] = {}
        self._image_lookup: dict[str, str] = {}
        self._audio_lookup: dict[str, str] = {}
        self._id_to_entry: dict[str, dict[str, Any]] = {}

        self._refresh_lock = asyncio.Lock()
        self.last_sync_ts: float = 0.0
        self.last_sync_ok: bool = False
        self.last_sync_error: str | None = None
        self.total_live_pollinations: int = 0

        self.apply_raw_pollinations(SEED_POLLINATIONS_RAW, is_live=False)

    def apply_raw_pollinations(
        self, raw_models: list[dict[str, Any]], is_live: bool = True
    ) -> None:
        """Filter and rebuild all registries in-place so imported dict references stay current."""
        new_models: dict[str, dict[str, Any]] = {
            k: dict(v) for k, v in STATIC_EXTERNAL_TEXT_MODELS.items()
        }
        external_ids = {v["id"] for v in new_models.values()}
        new_images: dict[str, dict[str, Any]] = {}
        new_audio: dict[str, dict[str, Any]] = {}
        new_decisions: dict[str, dict[str, Any]] = {}
        new_safety: dict[str, dict[str, Any]] = {}

        for raw in raw_models:
            if not isinstance(raw, dict) or not raw.get("name"):
                continue
            if not is_model_within_budget(raw):
                continue

            cat = (raw.get("category") or "").lower()
            name = str(raw["name"])

            if cat == "text":
                out_mods = raw.get("output_modalities") or ["text"]
                # Keep specialized guard models in safety_models, out of user chat MODELS.
                if raw.get("is_specialized") or "audio" in out_mods:
                    if (
                        "guard" in name.lower()
                        or "safety" in " ".join(raw.get("aliases") or []).lower()
                    ):
                        new_safety[name] = _normalize_text_entry(raw)
                    continue
                if name in external_ids:
                    continue
                key = _make_short_key(name, new_models)
                new_models[key] = _normalize_text_entry(raw)

            elif cat == "image":
                key = _make_short_key(name, new_images)
                new_images[key] = _normalize_media_entry(raw)

            elif cat == "audio":
                new_audio[name] = _normalize_media_entry(raw)

            elif cat == "decision":
                new_decisions[name] = _normalize_media_entry(raw)

        # Ensure critical defaults exist even if a live API response omits them transiently.
        if FALLBACK_MODEL_KEY not in new_models:
            for seed in SEED_POLLINATIONS_RAW:
                if seed["name"] == "nvidia/nemotron-3.5-lightning":
                    new_models[FALLBACK_MODEL_KEY] = _normalize_text_entry(seed)
                    break

        if not new_images:
            for seed in SEED_POLLINATIONS_RAW:
                if seed.get("category") == "image":
                    key = _make_short_key(seed["name"], new_images)
                    new_images[key] = _normalize_media_entry(seed)

        for k, v in STATIC_VERTEX_IMAGE_MODELS.items():
            new_images.setdefault(k, dict(v))

        if not new_decisions:
            for seed in SEED_POLLINATIONS_RAW:
                if seed.get("category") == "decision":
                    new_decisions[seed["name"]] = _normalize_media_entry(seed)

        # Mutate in-place so existing module references (`MODELS`, `MODEL_LIST`, `IMAGE_MODELS`) update.
        self.models.clear()
        self.models.update(new_models)

        self.image_models.clear()
        self.image_models.update(new_images)

        self.audio_models.clear()
        self.audio_models.update(new_audio)

        self.decision_models.clear()
        self.decision_models.update(new_decisions)

        self.safety_models.clear()
        self.safety_models.update(new_safety)

        self._rebuild_indexes()

        if is_live:
            self.last_sync_ts = time.time()
            self.last_sync_ok = True
            self.last_sync_error = None
            self.total_live_pollinations = len(raw_models)

    def _rebuild_indexes(self) -> None:
        self._text_lookup.clear()
        self._image_lookup.clear()
        self._audio_lookup.clear()
        self._id_to_entry.clear()

        for key, entry in self.models.items():
            self._text_lookup[key] = key
            self._text_lookup[entry["id"]] = key
            self._id_to_entry[entry["id"]] = entry
            for alias in entry.get("aliases") or []:
                self._text_lookup.setdefault(alias, key)

        for key, entry in self.image_models.items():
            self._image_lookup[key] = key
            self._image_lookup[entry["id"]] = key
            self._id_to_entry[entry["id"]] = entry
            for alias in entry.get("aliases") or []:
                self._image_lookup.setdefault(alias, key)

        for key, entry in self.audio_models.items():
            self._audio_lookup[key] = key
            self._audio_lookup[entry["id"]] = key
            self._id_to_entry[entry["id"]] = entry
            for alias in entry.get("aliases") or []:
                self._audio_lookup.setdefault(alias, key)

        for entry in self.decision_models.values():
            self._id_to_entry[entry["id"]] = entry

        for entry in self.safety_models.values():
            self._id_to_entry[entry["id"]] = entry

    async def refresh(
        self,
        session: aiohttp.ClientSession | None = None,
        timeout: int = 15,
    ) -> bool:
        """Fetch live models from gen.pollinations.ai/models and apply policy filter."""
        async with self._refresh_lock:
            own_session = False
            try:
                if session is None:
                    session = aiohttp.ClientSession()
                    own_session = True

                async with session.get(
                    POLLINATIONS_MODELS_URL,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as resp:
                    if resp.status != 200:
                        self.last_sync_ok = False
                        self.last_sync_error = f"HTTP {resp.status}"
                        return False
                    data = await resp.json()
                    if not isinstance(data, list) or not data:
                        self.last_sync_ok = False
                        self.last_sync_error = "Unexpected empty catalog payload"
                        return False
                    self.apply_raw_pollinations(data, is_live=True)
                    return True
            except Exception as exc:
                self.last_sync_ok = False
                self.last_sync_error = str(exc)
                return False
            finally:
                if own_session and session is not None and not session.closed:
                    await session.close()

    def resolve_text_key(self, name_or_key: str | None) -> str | None:
        """Resolve a registry key, canonical ID, alias, or legacy name to a current MODELS key."""
        if not name_or_key:
            return None
        raw = str(name_or_key).strip()
        if raw in self._text_lookup:
            return self._text_lookup[raw]
        mapped = LEGACY_TEXT_MODEL_MAP.get(raw)
        if mapped and mapped in self._text_lookup:
            return self._text_lookup[mapped]
        return None

    def resolve_image_entry(self, name_or_key: str | None) -> dict[str, Any]:
        """Resolve an image model key/alias/legacy ID strictly within budget-approved IMAGE_MODELS."""
        if name_or_key:
            raw = str(name_or_key).strip()
            key = self._image_lookup.get(raw)
            if not key:
                mapped = LEGACY_IMAGE_MODEL_MAP.get(raw)
                if mapped:
                    key = self._image_lookup.get(mapped)
            if key and key in self.image_models:
                return self.image_models[key]

        # Healthy default image model
        if DEFAULT_IMAGE_MODEL in self.image_models and is_model_healthy(
            self.image_models[DEFAULT_IMAGE_MODEL]
        ):
            return self.image_models[DEFAULT_IMAGE_MODEL]
        for entry in self.image_models.values():
            if is_model_healthy(entry):
                return entry
        return next(iter(self.image_models.values()))

    def get_tts_models(self) -> dict[str, dict[str, Any]]:
        return {
            k: v
            for k, v in self.audio_models.items()
            if "audio" in (v.get("output_modalities") or [])
        }

    def get_stt_models(self) -> dict[str, dict[str, Any]]:
        return {
            k: v
            for k, v in self.audio_models.items()
            if "audio" in (v.get("input_modalities") or [])
            and "text" in (v.get("output_modalities") or [])
        }

    def resolve_tts_entry(self, name_or_key: str | None) -> dict[str, Any]:
        tts = self.get_tts_models()
        if name_or_key:
            raw = str(name_or_key).strip()
            key = self._audio_lookup.get(raw)
            if key and key in tts:
                return tts[key]
        if DEFAULT_TTS_MODEL in tts:
            return tts[DEFAULT_TTS_MODEL]
        return next(iter(tts.values()))

    def get_decision_candidates(self) -> list[dict[str, Any]]:
        """Return healthy decision models ordered strictly: FREE first, then cheapest QUEST."""
        candidates = [m for m in self.decision_models.values() if is_model_healthy(m)]
        if not candidates:
            candidates = list(self.decision_models.values())

        def _sort_key(entry: dict[str, Any]) -> tuple[int, float, float]:
            tier_rank = 0 if entry.get("access_tier") == "free" else 1
            cost = _to_float((entry.get("pricing") or {}).get("promptTextTokens"))
            sr = _to_float((entry.get("health") or {}).get("success_rate") or 95.0)
            return (tier_rank, cost, -sr)

        return sorted(candidates, key=_sort_key)

    def get_fallback_chain(
        self,
        exclude_key: str | None = None,
        require_vision: bool = False,
        require_tools: bool = False,
        allow_vertex: bool = True,
        allow_metered: bool = True,
    ) -> list[str]:
        """Return ordered healthy low-cost fallback keys for Pollinations/external failover."""
        preferred = [
            FALLBACK_MODEL_KEY,
            "gpt-5-nano",
            "gpt-6-luna",
            "gpt-5.4-nano",
            "deepseek-v4.1-flash",
            "glm-5.3-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.5-flash",
        ]
        chain: list[str] = []
        seen: set[str] = set()
        if exclude_key:
            seen.add(exclude_key)

        vertex_providers = ("vertex", "vertex_meta")

        def _is_disallowed(entry: dict[str, Any]) -> bool:
            if not allow_vertex and entry.get("provider") in vertex_providers:
                return True
            if not allow_metered and entry.get("access_tier") not in ("free", "external"):
                return True
            return False

        def _collect(need_tools: bool) -> None:
            for key in preferred:
                if key in seen or key not in self.models:
                    continue
                entry = self.models[key]
                if _is_disallowed(entry):
                    continue
                if require_vision and not entry.get("vision"):
                    continue
                if need_tools and not entry.get("tools"):
                    continue
                if is_model_healthy(entry):
                    chain.append(key)
                    seen.add(key)

            if not chain:
                for key, entry in self.models.items():
                    if key in seen:
                        continue
                    if _is_disallowed(entry):
                        continue
                    if require_vision and not entry.get("vision"):
                        continue
                    if need_tools and not entry.get("tools"):
                        continue
                    if is_model_healthy(entry):
                        chain.append(key)
                        seen.add(key)
                        break

        _collect(require_tools)
        if not chain and require_tools:
            # Degrade gracefully to non-tool fallbacks when no healthy tool-capable model exists.
            _collect(False)

        if not chain and FALLBACK_MODEL_KEY in self.models:
            chain.append(FALLBACK_MODEL_KEY)
        return chain

    def get_entry_by_id(self, model_id: str) -> dict[str, Any] | None:
        return self._id_to_entry.get(model_id)

    def get_health_summary(self) -> dict[str, Any]:
        counts = {"healthy": 0, "degraded": 0, "down": 0, "unknown": 0}
        polli_text = [m for m in self.models.values() if m.get("provider") == "pollinations"]
        for entry in (
            polli_text
            + list(self.image_models.values())
            + list(self.audio_models.values())
            + list(self.decision_models.values())
        ):
            status = str((entry.get("health") or {}).get("status") or "unknown").lower()
            counts[status if status in counts else "unknown"] += 1

        return {
            "text_pollinations": len(polli_text),
            "text_external": len(self.models) - len(polli_text),
            "image": len(self.image_models),
            "audio": len(self.audio_models),
            "decision": len(self.decision_models),
            "total_live_pollinations": self.total_live_pollinations,
            "health_counts": counts,
            "last_sync_ts": self.last_sync_ts,
            "last_sync_ok": self.last_sync_ok,
            "last_sync_error": self.last_sync_error,
        }


catalog = ModelCatalog()
