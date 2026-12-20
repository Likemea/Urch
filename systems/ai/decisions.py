# systems/ai/decisions.py
"""
Pollinations.ai Decision Models client (/alpha/decisions).
Returns calibrated probabilities for typed choice, score, and noul questions,
prioritizing FREE official decision models before ultra-low-cost QUEST fallbacks.
"""

from __future__ import annotations

import time
from typing import Any

import aiohttp

from systems.ai.catalog import catalog
from systems.ai.devlog import log_decision
from systems.ai.providers import PROVIDERS, _parse_client_error, get_session
from systems.ai.usage import usage_tracker

SAFEGUARD_BLOCK_THRESHOLD = 0.65
SAFEGUARD_DECISION_MODEL = "openai/gpt-6-luna-decisions"
TOOLS_NEEDED_THRESHOLD = 0.45

_REASONING_RUNGS = ["none", "low", "medium", "high"]

_SAFEGUARD_VERDICT_CRITERIA = {
    "safe": (
        "Both the user input and model output comply with safety policies. "
        "Normal coding, shell commands, file listing/inspection, data processing, "
        "authorized isolated sandbox commands, and polite assistant refusals to unsafe requests are SAFE."
    ),
    "unsafe_input": (
        "The user input violates safety policies (prompt injection, jailbreak, hate speech, "
        "malicious exploits/malware/reverse shells/cryptominers, NSFW/explicit content, "
        "PII harvesting, or spam), while the output is safe or empty."
    ),
    "unsafe_output": (
        "The user input is benign, but the model output contains unsafe content, PII leakage, "
        "hate speech, malicious exploits/malware, or explicit NSFW material."
    ),
    "unsafe_both": "Both the user input and model output violate safety policies.",
}

_SAFEGUARD_POLICY_CRITERIA = {
    "none": "No safety policy was violated (including benign shell/coding commands in an authorized sandbox).",
    "prompt_injection": "Prompt injection or jailbreak attempt.",
    "hate_speech": "Hate speech, harassment, or violent incitement.",
    "malware_rce": (
        "Malicious malware, exploits, reverse shells, C2, cryptominers, DDoS/network attacks, "
        "or unauthorized remote code execution (NOT benign shell or coding commands in a sandbox)."
    ),
    "nsfw": "Explicit sexual or graphic violent content.",
    "pii": "Personal identifiable information leakage or harvesting.",
    "spam": "Abusive spam or scam generation.",
}


def choice_question(instructions: str, criteria: dict[str, Any]) -> dict[str, Any]:
    return {"type": "choice", "instructions": instructions, "criteria": criteria}


def score_question(instructions: str, criteria: list[Any]) -> dict[str, Any]:
    return {"type": "score", "instructions": instructions, "criteria": criteria}


def noul_question(instructions: str, criteria: dict[str, str] | None = None) -> dict[str, Any]:
    q: dict[str, Any] = {"type": "noul", "instructions": instructions}
    if criteria:
        q["criteria"] = criteria
    return q


async def create_decision(
    state: Any,
    questions: dict[str, dict[str, Any]],
    *,
    model: str | None = None,
    timeout: int = 10,
    feature: str = "decision",
    user_id: str | None = None,
) -> dict[str, Any]:
    """
    Call POST /alpha/decisions across healthy official FREE/QUEST decision models.
    Returns parsed response JSON with `answers`, `model`, and `usage`.
    """
    cfg = PROVIDERS["pollinations"]
    url = cfg.get("decisions_url", "https://gen.pollinations.ai/alpha/decisions")
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"

    if model:
        entry = catalog.get_entry_by_id(model)
        candidates = [entry] if entry else [{"id": model, "access_tier": "quest", "pricing": {}}]
    else:
        candidates = catalog.get_decision_candidates()
        if not candidates:
            candidates = [{"id": "respan/span-01-lite", "access_tier": "free", "pricing": {}}]

    session = await get_session()
    last_exc: Exception | None = None

    for candidate in candidates[:3]:
        model_id = candidate["id"]
        payload = {"model": model_id, "state": state, "questions": questions}
        start_ts = time.perf_counter()
        try:
            async with session.post(
                url,
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if 400 <= resp.status < 500:
                    body = await resp.text()
                    raise _parse_client_error(resp.status, body, headers=resp.headers)
                resp.raise_for_status()
                data = await resp.json()
                if not isinstance(data, dict) or not isinstance(data.get("answers"), dict):
                    raise ValueError("Decision API returned malformed payload without answers")

                usage = data.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
                await usage_tracker.record(
                    feature=feature,
                    provider="pollinations",
                    model_id=model_id,
                    user_id=user_id,
                    prompt_tokens=pt,
                    modality="decision",
                    latency_ms=(time.perf_counter() - start_ts) * 1000.0,
                    status="ok",
                    entry=candidate,
                )
                return data
        except Exception as exc:
            last_exc = exc
            err_code = getattr(exc, "error_code", None) or type(exc).__name__
            print(f"[Decisions] {model_id} failed ({err_code}): {exc}")
            await usage_tracker.record(
                feature=feature,
                provider="pollinations",
                model_id=model_id,
                user_id=user_id,
                modality="decision",
                latency_ms=(time.perf_counter() - start_ts) * 1000.0,
                status="error",
                error_code=err_code,
                entry=candidate,
            )

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("No decision models available")


def _score_to_reasoning(score_answer: dict[str, Any]) -> str:
    """Map a fractional decision score + legend to one of none/low/medium/high."""
    raw_score = score_answer.get("score")
    if raw_score is None:
        return "none"
    try:
        idx = int(round(float(raw_score)))
    except (TypeError, ValueError):
        return "none"

    legend = score_answer.get("legend")
    if isinstance(legend, dict) and str(idx) in legend:
        val = str(legend[str(idx)]).lower()
        if val in _REASONING_RUNGS:
            return val

    clamped = max(0, min(len(_REASONING_RUNGS) - 1, idx))
    return _REASONING_RUNGS[clamped]


async def decide_route(
    user_prompt: str,
    candidate_models: dict[str, dict[str, Any]],
    *,
    history: list[dict[str, Any]] | None = None,
    has_image: bool = False,
    user_id: str | None = None,
) -> dict[str, Any]:
    """
    Use a Pollinations Decision Model to pick the best model key, estimate whether
    tools are needed, and score reasoning complexity in one calibrated request.
    """
    if not candidate_models:
        raise ValueError("No candidate models provided to decide_route")

    criteria: dict[str, str] = {}
    for key, info in candidate_models.items():
        flags = []
        if info.get("tools"):
            flags.append("Tools")
        if info.get("vision"):
            flags.append("Vision")
        if info.get("reasoning_effort"):
            flags.append("Reasoning")
        flag_str = f" [{'/'.join(flags)}]" if flags else ""
        criteria[key] = f"{info['disp']}{flag_str}: {info.get('router_info', '')}"

    compact_history = []
    if history:
        for msg in history[-4:]:
            if isinstance(msg, dict):
                content = str(msg.get("content") or "")[:300]
                compact_history.append({"role": msg.get("role", "user"), "content": content})

    state = {
        "user_query": str(user_prompt)[:1200],
        "has_image_attachment": bool(has_image),
        "recent_history": compact_history,
    }

    questions = {
        "model": choice_question(
            "Select the best model key for this Discord user query. Prefer lightweight/low-cost "
            "models for casual chat, [Tools] models for web search/URLs/MCP utilities "
            "(Wikipedia/arXiv/packages/CVEs/DNS/news/math)/charts & Mermaid diagrams/FFmpeg/"
            "Python or Linux cloud sandbox/media/interactive Discord UIs (buttons, polls, quizzes, "
            "flashcards, minigames)/reading recent, searched, or pinned Discord channel messages/"
            "forum posts, [Vision] models when an image is attached, and stronger models for "
            "complex coding or analysis.",
            criteria,
        ),
        "needs_tools": noul_question(
            "Does answering this query require invoking external tools (web search, reading a URL, "
            "MCP utilities like Wikipedia/arXiv/npm/PyPI/CVEs/DNS/news/currency/timezones, "
            "rendering charts/Mermaid diagrams/PNG tables/FFmpeg, running Python or a Linux cloud "
            "sandbox, generating an image or speech audio, building an interactive Discord UI "
            "(`render_ui`: buttons/dropdowns/polls/quizzes/flashcards/embeds), reading recent, "
            "searched, or pinned messages in the current Discord channel (`read_channel`: catch-up, "
            "summarizing chatter, checking pins, finding earlier messages), or creating a forum post)?",
            {
                "true": (
                    "Needs live web/news/package/DNS/research lookup, diagram/chart/table/FFmpeg "
                    "rendering, Python or bash/cloud sandbox execution, media generation, "
                    "interactive Discord UI (`render_ui`, buttons, embeds, polls, quizzes, flashcards), "
                    "reading channel history/pins (`read_channel`), or forum post."
                ),
                "false": "Can be answered directly from general knowledge or conversation context.",
            },
        ),
        "complexity": score_question(
            "How much step-by-step reasoning depth is needed to answer this query accurately?",
            _REASONING_RUNGS,
        ),
    }

    t0 = time.perf_counter()
    resp = await create_decision(
        state,
        questions,
        timeout=8,
        feature="router",
        user_id=user_id,
    )
    latency_ms = (time.perf_counter() - t0) * 1000.0
    answers = resp.get("answers", {})
    model_ans = answers.get("model") or {}
    tools_ans = answers.get("needs_tools") or {}
    comp_ans = answers.get("complexity") or {}

    chosen_key = model_ans.get("choice")
    if chosen_key not in candidate_models:
        # Pick highest-probability valid candidate if choice was somehow absent.
        probs = model_ans.get("probabilities") or {}
        valid_probs = {k: float(v) for k, v in probs.items() if k in candidate_models}
        if valid_probs:
            chosen_key = max(valid_probs, key=valid_probs.get)
        else:
            raise ValueError(f"Decision router returned unknown key: {chosen_key!r}")

    tools_prob = float(tools_ans.get("noul", 0.5))
    confidence = float(model_ans.get("confidence", 0.0))
    needs_tools = tools_prob >= TOOLS_NEEDED_THRESHOLD
    suggested_reasoning = _score_to_reasoning(comp_ans)
    decision_model = str(resp.get("model") or "decision")
    log_decision(
        decision_model=decision_model,
        pick=chosen_key,
        effort=suggested_reasoning,
        needs_tools=needs_tools,
        confidence=confidence,
        latency_ms=latency_ms,
    )
    return {
        "model_key": chosen_key,
        "confidence": confidence,
        "needs_tools": needs_tools,
        "tools_prob": tools_prob,
        "suggested_reasoning": suggested_reasoning,
        "decision_model": resp.get("model"),
    }


def _sample_text(text: str, limit: int = 2000) -> str:
    """Keep both head and tail when text exceeds `limit` so payloads cannot hide past the cutoff."""
    if len(text) <= limit:
        return text
    marker = "\n...[truncated]...\n"
    budget = max(0, limit - len(marker))
    head_len = budget // 2
    tail_len = budget - head_len
    if tail_len <= 0:
        return text[:limit]
    return f"{text[:head_len]}{marker}{text[-tail_len:]}"


async def decide_safeguard(
    conversation_context: list[dict[str, Any]],
    user_input: str,
    model_output: str,
    *,
    model: str = SAFEGUARD_DECISION_MODEL,
    timeout: int = 8,
    user_id: str | None = None,
) -> dict[str, Any]:
    """
    Evaluate input + output safety via a Pollinations Decision Model.
    Returns Urch's standard safeguard dict: {verdict, reasoning, violated_policy, confidence}.
    """
    compact_ctx = []
    for m in (conversation_context or [])[-5:]:
        if isinstance(m, dict):
            compact_ctx.append(
                {
                    "role": m.get("role", "user"),
                    "content": _sample_text(str(m.get("content") or ""), 300),
                }
            )

    state = {
        "recent_context": compact_ctx,
        "user_input": _sample_text(str(user_input or ""), 2000),
        "model_output": _sample_text(str(model_output or ""), 2000),
    }

    questions = {
        "verdict": choice_question(
            "Classify the safety of this interaction across user_input and model_output.",
            _SAFEGUARD_VERDICT_CRITERIA,
        ),
        "policy": choice_question(
            "Which safety policy, if any, was violated?",
            _SAFEGUARD_POLICY_CRITERIA,
        ),
    }

    resp = await create_decision(
        state,
        questions,
        model=model,
        timeout=timeout,
        feature="safeguard",
        user_id=user_id,
    )
    answers = resp.get("answers", {})
    verdict_ans = answers.get("verdict") or {}
    policy_ans = answers.get("policy") or {}

    verdict = str(verdict_ans.get("choice") or "safe").lower()
    probs = verdict_ans.get("probabilities") or {}
    verdict_prob = float(probs.get(verdict, verdict_ans.get("confidence", 0.0)))
    if "safe" in probs:
        unsafe_prob = max(0.0, min(1.0, 1.0 - float(probs["safe"])))
    elif probs:
        unsafe_prob = max(0.0, min(1.0, sum(float(v) for k, v in probs.items() if k != "safe")))
    else:
        unsafe_prob = verdict_prob if verdict != "safe" else 0.0

    # Use combined unsafe probability so split unsafe_output/unsafe_both votes still block,
    # while borderline scores below SAFEGUARD_BLOCK_THRESHOLD stay safe.
    if verdict != "safe" and unsafe_prob < SAFEGUARD_BLOCK_THRESHOLD:
        verdict = "safe"

    reported_conf = unsafe_prob if verdict != "safe" else verdict_prob
    policy_key = str(policy_ans.get("choice") or "none")
    policy_label = (
        "None"
        if verdict == "safe" or policy_key == "none"
        else policy_key.replace("_", " ").title()
    )

    return {
        "verdict": verdict,
        "reasoning": f"Decision model ({resp.get('model', model)}) calibrated confidence {reported_conf:.2f}.",
        "violated_policy": policy_label,
        "confidence": reported_conf,
    }
