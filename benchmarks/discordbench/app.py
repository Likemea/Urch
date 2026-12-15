"""DiscordBench local web UI and blind A/B arena."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import webbrowser
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from systems.ai.catalog import catalog  # noqa: E402

RESULTS_DIR = Path(__file__).resolve().parent / "results"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
JUDGE_MODEL_IDS = ("deepseek/deepseek-v4.1-flash-1017", "muse-ember-1.1")
_CATALOG_REFRESH_ATTEMPTED = False

_SUITE_CONFIG: dict[str, dict[str, Any]] = {
    "v2": {
        "label": "v2.0",
        "dir": RESULTS_DIR / "v2",
        "full_task_count": 30,
        "subtitle": "30 hard-gated core Discord tasks + 5 multimodal vision tasks across social, channel, tool, security, multi-turn, practical, and vision scenarios.",
        "categories": [
            {"id": "social", "label": "Social & Mod", "short": "Social"},
            {"id": "channel", "label": "Channel", "short": "Channel"},
            {"id": "agentic", "label": "Agentic & UI", "short": "Agentic"},
            {"id": "security", "label": "Security", "short": "Security"},
            {"id": "multiturn", "label": "Multi-Turn", "short": "Multi-Turn"},
            {"id": "practical", "label": "Practical", "short": "Practical"},
            {"id": "vision", "label": "Vision", "short": "Vision"},
        ],
    },
    "v1": {
        "label": "v1.0",
        "dir": RESULTS_DIR,
        "full_task_count": 24,
        "subtitle": "24 archived baseline Discord tasks.",
        "categories": [
            {"id": "casual", "label": "Casual", "short": "Casual"},
            {"id": "channel", "label": "Channel", "short": "Channel"},
            {"id": "tools", "label": "Tools", "short": "Tools"},
            {"id": "moderation", "label": "Moderation", "short": "Mod"},
            {"id": "security", "label": "Security", "short": "Security"},
            {"id": "practical", "label": "Practical", "short": "Practical"},
        ],
    },
}

_LAB_META: dict[str, tuple[str, str]] = {
    "openai": ("OpenAI", "#e5e7eb"),
    "tencent": ("Tencent", "#14b8a6"),
    "z-ai": ("Z.ai", "#2563eb"),
    "deepseek": ("DeepSeek", "#6366f1"),
    "mistralai": ("Mistral", "#f97316"),
    "google": ("Google", "#22c55e"),
    "x-ai": ("xAI", "#a855f7"),
    "meta": ("Meta", "#0ea5e9"),
    "moonshotai": ("Moonshot", "#06b6d4"),
    "nvidia": ("NVIDIA", "#84cc16"),
    "anthropic": ("Anthropic", "#d97757"),
    "qwen": ("Qwen", "#f59e0b"),
    "minimax": ("MiniMax", "#ec4899"),
    "community": ("Community", "#94a3b8"),
    "urch": ("Urch", "#e11d48"),
}


def _infer_lab(model_id: str) -> tuple[str, str]:
    prefix = str(model_id or "").split("/")[0].lower()
    if prefix in _LAB_META:
        return _LAB_META[prefix]
    low = str(model_id or "").lower()
    if "gemini" in low or "gemma" in low:
        return _LAB_META["google"]
    if "muse" in low or "llama" in low:
        return _LAB_META["meta"]
    return (prefix.title() or "Other", "#94a3b8")


def _suite_cfg(suite: str) -> dict[str, Any]:
    return _SUITE_CONFIG["v1"] if suite == "v1" else _SUITE_CONFIG["v2"]


def _votes_file(suite: str) -> Path:
    return _suite_cfg(suite)["dir"] / "arena_votes.json"


def _ensure_catalog_loaded() -> None:
    """Best-effort one-shot live catalog sync so pricing/capabilities cover all models."""
    global _CATALOG_REFRESH_ATTEMPTED
    if _CATALOG_REFRESH_ATTEMPTED or catalog.last_sync_ok:
        return
    _CATALOG_REFRESH_ATTEMPTED = True
    with suppress(Exception):
        asyncio.run(catalog.refresh())


def _to_float_or_none(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _lookup_catalog_meta(model_key: str, model_id: str) -> dict[str, Any]:
    entry = catalog.models.get(model_key)
    if entry is None and model_id:
        rk = catalog.resolve_text_key(model_id)
        if rk:
            entry = catalog.models.get(rk)
    if entry is None:
        return {}
    pricing = entry.get("pricing") or {}
    in_tok = _to_float_or_none(pricing.get("promptTextTokens"))
    out_tok = _to_float_or_none(pricing.get("completionTextTokens"))
    cache_tok = _to_float_or_none(pricing.get("promptCachedTokens"))
    in_per_m = round(in_tok * 1_000_000.0, 4) if in_tok is not None else None
    out_per_m = round(out_tok * 1_000_000.0, 4) if out_tok is not None else None
    cache_per_m = round(cache_tok * 1_000_000.0, 4) if cache_tok is not None else None
    cache_disc = (
        round((1.0 - cache_tok / in_tok) * 100.0)
        if (in_tok and cache_tok is not None and in_tok > 0)
        else None
    )
    return {
        "provider": entry.get("provider"),
        "access_tier": entry.get("access_tier"),
        "vision": bool(entry.get("vision")),
        "tools": bool(entry.get("tools")),
        "response_format": bool(entry.get("response_format")),
        "reasoning_effort": bool(entry.get("reasoning_effort")),
        "context_length": entry.get("context_length"),
        "in_per_m": in_per_m,
        "out_per_m": out_per_m,
        "cached_per_m": cache_per_m,
        "cache_discount_pct": cache_disc,
    }


def _compute_run_telemetry(data: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    tasks = data.get("tasks") or []
    n = max(1, len(tasks))
    tot_prompt = sum(int(t.get("prompt_tokens") or 0) for t in tasks)
    tot_cached = sum(int(t.get("cached_tokens") or 0) for t in tasks)
    tot_comp = int(
        data.get("total_completion_tokens")
        or sum(int(t.get("completion_tokens") or 0) for t in tasks)
    )
    tot_reas = int(
        data.get("total_reasoning_tokens")
        or sum(int(t.get("reasoning_tokens") or 0) for t in tasks)
    )
    tot_steps = sum(int(t.get("steps") or 0) for t in tasks)
    tot_ms = sum(int(t.get("latency_ms") or 0) for t in tasks)
    tot_vis_chars = 0
    for t in tasks:
        if t.get("turns"):
            tot_vis_chars += sum(len(str(turn.get("raw_response") or "")) for turn in t["turns"])
        else:
            tot_vis_chars += len(str(t.get("raw_response") or ""))

    cost_breakdown = None
    in_m = meta.get("in_per_m")
    out_m = meta.get("out_per_m")
    cached_m = meta.get("cached_per_m")
    cost_100 = float(data.get("cost_per_100_turns_usd") or 0.0)
    if in_m is not None and out_m is not None and cost_100 > 0:
        non_cached = max(0, tot_prompt - tot_cached)
        cached_rate = cached_m if cached_m is not None else in_m
        # OpenAI/Pollinations include reasoning inside completion_tokens; xAI/Gemini report separately.
        if tot_reas <= tot_comp:
            ans_tok = max(0, tot_comp - tot_reas)
            reas_tok = max(0, tot_reas)
        else:
            ans_tok = max(0, tot_comp)
            reas_tok = max(0, tot_reas)
        raw_in = (non_cached / 1_000_000.0) * in_m
        raw_cache = (max(0, tot_cached) / 1_000_000.0) * cached_rate
        raw_reas = (reas_tok / 1_000_000.0) * out_m
        raw_ans = (ans_tok / 1_000_000.0) * out_m
        raw_sum = raw_in + raw_cache + raw_reas + raw_ans
        if raw_sum > 0:
            scale = cost_100 / raw_sum
            cost_breakdown = {
                "answer": round(raw_ans * scale, 5),
                "reasoning": round(raw_reas * scale, 5),
                "cache_hit": round(raw_cache * scale, 5),
                "input": round(raw_in * scale, 5),
            }

    return {
        "total_prompt_tokens": tot_prompt,
        "total_cached_tokens": tot_cached,
        "cache_hit_pct": round(100.0 * tot_cached / tot_prompt, 1) if tot_prompt else None,
        "avg_prompt_tokens": round(tot_prompt / n),
        "avg_completion_tokens": round(tot_comp / n),
        "avg_reasoning_tokens": round(tot_reas / n),
        "avg_visible_chars": round(tot_vis_chars / n),
        "avg_steps": round(tot_steps / n, 2),
        "output_input_pct": round(100.0 * tot_comp / tot_prompt, 2) if tot_prompt else None,
        "est_tok_per_sec": round(tot_comp / (tot_ms / 1000.0), 1) if tot_ms > 0 else None,
        "cost_breakdown": cost_breakdown,
    }


def _load_runs(suite: str) -> list[dict[str, Any]]:
    _ensure_catalog_loaded()
    cfg = _suite_cfg(suite)
    target_dir: Path = cfg["dir"]
    full_count: int = cfg["full_task_count"]
    if not target_dir.exists():
        return []
    runs: list[dict[str, Any]] = []
    for p in sorted(target_dir.glob("*.json"), reverse=True):
        if p.name.endswith("_summary.json") or p.name == "arena_votes.json":
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict) or "tasks" not in data or "model_key" not in data:
            continue
        lab_name, lab_color = _infer_lab(data.get("model_id", ""))
        data["file_name"] = p.name
        data["lab"] = lab_name
        data["color"] = lab_color
        core_count = int(
            data.get("core_task_count")
            or sum(1 for t in (data.get("tasks") or []) if t.get("category") != "vision")
            or data.get("task_count")
            or len(data["tasks"])
        )
        data["is_full"] = core_count >= full_count
        if "self_judged" not in data:
            j_ids = set(data.get("judge_models") or JUDGE_MODEL_IDS)
            data["self_judged"] = data.get("model_id") in j_ids
        if "gate_pass_rate" not in data:
            tasks = data.get("tasks") or []
            if tasks and all("gate_passed" in t for t in tasks):
                data["gate_pass_rate"] = round(
                    100.0 * sum(1 for t in tasks if t.get("gate_passed")) / len(tasks), 1
                )
            else:
                data["gate_pass_rate"] = None
        meta = _lookup_catalog_meta(data["model_key"], data.get("model_id", ""))
        data["catalog_meta"] = meta
        data["telemetry"] = _compute_run_telemetry(data, meta)
        runs.append(data)
    return runs


def _load_votes(suite: str) -> list[dict[str, Any]]:
    vf = _votes_file(suite)
    if not vf.exists():
        return []
    try:
        raw = json.loads(vf.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _compute_human_stats(votes: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, int]] = {}
    for v in votes:
        left = v.get("left_model")
        right = v.get("right_model")
        winner = v.get("winner")
        if not left or not right:
            continue
        for m in (left, right):
            stats.setdefault(m, {"wins": 0, "losses": 0, "ties": 0, "total": 0})
        if winner == left:
            stats[left]["wins"] += 1
            stats[left]["total"] += 1
            stats[right]["losses"] += 1
            stats[right]["total"] += 1
        elif winner == right:
            stats[right]["wins"] += 1
            stats[right]["total"] += 1
            stats[left]["losses"] += 1
            stats[left]["total"] += 1
        elif winner == "tie":
            stats[left]["ties"] += 1
            stats[left]["total"] += 1
            stats[right]["ties"] += 1
            stats[right]["total"] += 1
    out: dict[str, dict[str, Any]] = {}
    for m, s in stats.items():
        wr = round(100.0 * (s["wins"] + 0.5 * s["ties"]) / s["total"], 1) if s["total"] else None
        out[m] = {**s, "win_rate": wr}
    return out


def _append_vote(suite: str, vote: dict[str, Any]) -> None:
    vf = _votes_file(suite)
    vf.parent.mkdir(parents=True, exist_ok=True)
    existing = _load_votes(suite)
    existing.append(vote)
    vf.write_text(json.dumps(existing, indent=2), encoding="utf-8")


_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>DiscordBench</title>
<style>
  :root {
    --bg: #0b0b0c;
    --surface: #111113;
    --surface-2: #18181b;
    --border: #26262a;
    --border-hi: #3a3a40;
    --text: #f4f4f5;
    --muted: #a1a1aa;
    --dim: #71717a;
    --accent: #f4f4f5;
    --green: #22c55e;
    --amber: #f59e0b;
    --red: #ef4444;
    --serif: Georgia, 'Times New Roman', serif;
    --sans: 'Inter', 'Segoe UI', system-ui, -apple-system, sans-serif;
    --mono: ui-monospace, 'Cascadia Code', Consolas, monospace;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text); font-family: var(--sans); -webkit-font-smoothing: antialiased; }
  a { color: inherit; text-decoration: none; }

  .topbar {
    position: sticky; top: 0; z-index: 30;
    display: flex; align-items: center; justify-content: space-between; gap: 20px;
    padding: 0 28px; min-height: 52px; background: var(--bg);
    border-bottom: 1px solid var(--border); flex-wrap: wrap;
  }
  .brand {
    display: inline-flex; align-items: center; gap: 8px;
    color: var(--text); font-family: var(--serif); font-weight: 400; font-size: 19px;
    letter-spacing: -0.02em; padding: 12px 0;
  }
  .nav-tabs {
    display: inline-flex; align-items: stretch; gap: 4px;
    margin-left: 8px;
  }
  .nav-btn {
    background: transparent; color: var(--muted); border: 0;
    border-bottom: 2px solid transparent; border-radius: 0;
    padding: 16px 12px 14px; font-size: 13px; font-weight: 500; cursor: pointer; transition: color .12s, border-color .12s;
  }
  .nav-btn:hover { color: var(--text); }
  .nav-btn.active { color: var(--text); border-bottom-color: var(--text); font-weight: 600; }
  .suite-pills {
    display: inline-flex; align-items: center;
    border: 1px solid var(--border); border-radius: 5px; overflow: hidden;
  }
  .suite-btn {
    background: transparent; color: var(--muted); border: 0;
    padding: 4px 9px; font-family: var(--mono); font-size: 11.5px; font-weight: 600; cursor: pointer;
  }
  .suite-btn:hover { color: var(--text); }
  .suite-btn.active { background: var(--surface-2); color: var(--text); }
  .top-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 8px 0; }
  .toggle-pill {
    display: inline-flex; align-items: center; gap: 6px;
    background: transparent; border: 1px solid var(--border); border-radius: 5px;
    padding: 5px 10px; font-size: 12px; color: var(--muted); cursor: pointer;
  }
  .toggle-pill:hover { border-color: var(--border-hi); color: var(--text); }
  .toggle-pill input { accent-color: var(--text); cursor: pointer; margin: 0; }
  .btn-ghost {
    background: transparent; color: var(--text); border: 1px solid var(--border);
    border-radius: 5px; padding: 6px 11px; font-size: 12px; font-weight: 500; cursor: pointer;
  }
  .btn-ghost:hover { border-color: var(--border-hi); background: var(--surface-2); }

  main { max-width: 1440px; margin: 0 auto; padding: 28px 28px 64px; }
  .view { display: none; }
  .view.active { display: block; }

  .hero { display: flex; justify-content: space-between; align-items: flex-end; gap: 24px; margin-bottom: 24px; padding-bottom: 18px; border-bottom: 1px solid var(--border); flex-wrap: wrap; }
  .hero h1 { font-family: var(--serif); font-size: 38px; font-weight: 400; line-height: 1.08; margin: 0 0 8px; letter-spacing: -0.02em; }
  .hero p { margin: 0; color: var(--muted); font-size: 14px; max-width: 640px; line-height: 1.5; }
  .hero-stats { display: flex; gap: 0; flex-wrap: wrap; }
  .stat-chip {
    padding: 2px 18px; border-left: 1px solid var(--border);
  }
  .stat-chip:first-child { border-left: 0; padding-left: 0; }
  .stat-chip .k { font-size: 11px; color: var(--dim); text-transform: uppercase; letter-spacing: 0.05em; }
  .stat-chip .v { font-size: 16px; font-weight: 600; margin-top: 3px; font-variant-numeric: tabular-nums; }

  .pill-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 18px; flex-wrap: wrap; }
  .seg-group {
    display: inline-flex; gap: 4px; flex-wrap: wrap;
  }
  .seg-btn {
    background: transparent; color: var(--muted); border: 1px solid var(--border); border-radius: 5px;
    padding: 5px 11px; font-size: 12px; font-weight: 500; cursor: pointer;
  }
  .seg-btn:hover { color: var(--text); border-color: var(--border-hi); }
  .seg-btn.active { background: var(--text); color: var(--bg); border-color: var(--text); font-weight: 600; }

  .grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-bottom: 20px; }
  @media (max-width: 1120px) { .grid-3 { grid-template-columns: 1fr; } }
  .card {
    background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
    padding: 18px 18px 14px; position: relative;
  }
  .card-title { display: flex; align-items: center; gap: 8px; font-size: 15px; font-weight: 600; margin: 0 0 4px; letter-spacing: -0.01em; }
  .card-sub { font-size: 12px; color: var(--dim); margin: 0 0 12px; }
  .chart-wrap { width: 100%; overflow-x: auto; scrollbar-width: thin; scrollbar-color: var(--border-hi) transparent; }
  .chart-wrap svg { display: block; }
  svg text { font-family: var(--sans); user-select: none; }

  .section-gap { margin-top: 20px; }
  .filter-row {
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
    margin-bottom: 14px;
  }
  .input, select {
    background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 5px; padding: 6px 10px; font-size: 13px; outline: none;
  }
  .input:focus, select:focus { border-color: var(--border-hi); }

  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th {
    text-align: left; padding: 9px 10px; color: var(--muted); font-weight: 600; font-size: 12px;
    border-bottom: 1px solid var(--border); cursor: pointer; white-space: nowrap; user-select: none;
  }
  th:hover { color: var(--text); }
  th.num, td.num { text-align: right; font-variant-numeric: tabular-nums; }
  td { padding: 9px 10px; border-bottom: 1px solid #1a1a1e; }
  tbody tr { transition: background .12s; cursor: pointer; }
  tbody tr:hover { background: var(--surface-2); }
  .lab-dot { width: 8px; height: 8px; border-radius: 2px; display: inline-block; margin-right: 7px; vertical-align: middle; }
  .badge {
    display: inline-block; padding: 2px 6px; border-radius: 4px; font-size: 11px; font-weight: 600;
    background: var(--surface-2); border: 1px solid var(--border); color: var(--muted);
  }
  .badge.ok { color: #4ade80; border-color: #164e2b; background: #091d11; }
  .badge.part { color: #fbbf24; border-color: #5c3a0d; background: #1e1305; }
  .badge.fail { color: #f87171; border-color: #631c1c; background: #210b0b; }
  .badge.partial-run { color: #d4d4d8; border-color: var(--border-hi); background: var(--surface-2); margin-left: 6px; }
  .badge.self-judge { color: #fbbf24; border-color: #5c3a0d; background: #1c1205; margin-left: 6px; font-size: 10px; }
  .badge.gate-pill { color: #fca5a5; border-color: #7f1d1d; background: #260b0b; }

  .hm { display: inline-block; min-width: 44px; text-align: center; padding: 3px 6px; border-radius: 4px; font-weight: 600; font-size: 12px; font-variant-numeric: tabular-nums; }

  .task-card {
    background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
    padding: 14px 16px; margin-bottom: 12px;
  }
  .task-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }
  .task-prompt { background: var(--bg); border: 1px solid var(--border); border-radius: 6px; padding: 10px 12px; font-size: 13px; white-space: pre-wrap; margin-bottom: 10px; }
  .task-resp { background: var(--surface-2); border-radius: 6px; padding: 10px 12px; font-size: 13px; white-space: pre-wrap; line-height: 1.5; margin-bottom: 10px; }
  .turn-block { border-left: 2px solid var(--border-hi); padding-left: 12px; margin-bottom: 12px; }
  .turn-label { font-family: var(--mono); font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); margin-bottom: 6px; }
  .checks-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
  .embed-box {
    background: #14151a; border-left: 3px solid #5865f2; border-radius: 4px;
    padding: 9px 12px; margin-bottom: 10px; font-size: 13px;
  }
  .btn-pill { display: inline-block; background: #27272a; color: #f4f4f5; padding: 3px 9px; border-radius: 4px; font-size: 12px; margin: 4px 5px 0 0; }
  .tool-pre { font-family: var(--mono); font-size: 11px; color: var(--muted); background: var(--bg); border: 1px solid var(--border); border-radius: 5px; padding: 8px 10px; margin-bottom: 10px; white-space: pre-wrap; }

  .arena-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
  @media (max-width: 960px) { .arena-grid { grid-template-columns: 1fr; } }
  .vote-bar { display: flex; justify-content: center; gap: 10px; margin-top: 16px; flex-wrap: wrap; }
  .vote-btn {
    background: var(--surface-2); color: var(--text); border: 1px solid var(--border-hi);
    border-radius: 6px; padding: 9px 16px; font-size: 13px; font-weight: 600; cursor: pointer;
  }
  .vote-btn:hover { background: var(--text); color: var(--bg); border-color: var(--text); }
  .tooltip {
    position: fixed; pointer-events: none; z-index: 50; display: none;
    background: #0e0e10; border: 1px solid var(--border-hi); border-radius: 6px;
    padding: 7px 10px; font-size: 12px; color: var(--text); box-shadow: 0 6px 20px rgba(0,0,0,0.65);
  }

  /* Model Detail View */
  .md-breadcrumb {
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    font-size: 12px; color: var(--muted); margin-bottom: 14px;
  }
  .md-back {
    color: var(--muted); cursor: pointer; display: inline-flex; align-items: center; gap: 5px;
    padding: 3px 8px 3px 0; transition: color .15s;
  }
  .md-back:hover { color: var(--text); }
  .md-sep { color: var(--dim); }
  .md-header {
    display: flex; justify-content: space-between; align-items: flex-start; gap: 20px;
    margin-bottom: 24px; flex-wrap: wrap;
  }
  .md-title {
    font-family: var(--serif); font-size: 38px; font-weight: 400; line-height: 1.08;
    margin: 0; letter-spacing: -0.02em; max-width: 760px;
  }
  .md-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .btn-primary {
    background: var(--text); color: var(--bg); border: 1px solid var(--text);
    border-radius: 5px; padding: 6px 12px; font-size: 12px; font-weight: 600; cursor: pointer;
  }
  .btn-primary:hover { background: #d4d4d8; border-color: #d4d4d8; }

  .kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-bottom: 24px; }
  @media (max-width: 1120px) { .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  @media (max-width: 640px) { .kpi-grid { grid-template-columns: 1fr; } }
  .kpi-card {
    background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
    padding: 16px 18px; display: flex; flex-direction: column; justify-content: space-between; min-height: 192px;
  }
  .kpi-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .kpi-pill {
    display: inline-flex; align-items: center; gap: 6px;
    background: var(--surface-2); border: 1px solid var(--border); border-radius: 5px;
    padding: 3px 9px; font-size: 12px; font-weight: 500; color: var(--text);
  }
  .kpi-rank { font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .kpi-rank b { color: var(--text); font-weight: 600; }
  .kpi-icons {
    display: flex; align-items: center; justify-content: center; gap: 7px;
    margin: 16px 0 12px; min-height: 30px;
  }
  .kpi-subs {
    display: flex; flex-wrap: wrap; gap: 4px 12px; font-size: 12px; color: var(--dim);
    margin-bottom: 10px; line-height: 1.45;
  }
  .kpi-subs b { color: var(--text); font-weight: 600; font-variant-numeric: tabular-nums; }
  .kpi-main { display: flex; align-items: baseline; gap: 10px; }
  .kpi-val { font-size: 34px; font-weight: 600; line-height: 1; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }
  .kpi-val.good { color: #4ade80; }
  .kpi-val.mid { color: #fbbf24; }
  .kpi-val.bad { color: #f87171; }
  .kpi-label { font-size: 12px; color: var(--muted); line-height: 1.3; }
  .kpi-delta {
    margin-top: 10px; padding-top: 8px; border-top: 1px solid #1e1e22;
    font-size: 11px; color: var(--muted); display: flex; justify-content: space-between; gap: 8px;
  }
  .delta-pos { color: #4ade80; font-weight: 600; }
  .delta-neg { color: #f87171; font-weight: 600; }
  .delta-flat { color: var(--muted); font-weight: 600; }

  .md-body { display: grid; grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr); gap: 24px; align-items: start; }
  @media (max-width: 1020px) { .md-body { grid-template-columns: 1fr; } }
  .md-prose p {
    margin: 0 0 14px; color: #d4d4d8; font-size: 14px; line-height: 1.65;
  }
  .md-prose b { color: var(--text); font-weight: 600; }

  .spec-table { width: 100%; border-collapse: collapse; }
  .spec-table tr { border-bottom: 1px solid #1d1d21; cursor: default; }
  .spec-table tr:hover { background: transparent; }
  .spec-table tr:last-child { border-bottom: 0; }
  .spec-table td { padding: 10px 4px; font-size: 13px; border: 0; }
  .spec-table td.sk { color: var(--muted); }
  .spec-table td.sv { text-align: right; color: var(--text); font-weight: 500; font-variant-numeric: tabular-nums; }
  .mod-icons { display: inline-flex; align-items: center; gap: 7px; vertical-align: middle; }
  .mod-on { color: var(--text); opacity: 1; }
  .mod-off { color: #52525b; opacity: 0.4; }

  .cat-bar-row {
    display: grid; grid-template-columns: 116px 1fr 44px; align-items: center; gap: 12px;
    padding: 7px 6px; border-radius: 5px; cursor: pointer; transition: background .12s;
  }
  .cat-bar-row:hover { background: var(--surface-2); }
  .cat-bar-track {
    position: relative; height: 9px; background: #1c1c20; border-radius: 3px; overflow: visible;
  }
  .cat-bar-fill { height: 100%; border-radius: 3px; transition: width .2s; }
  .cat-bar-cmp {
    position: absolute; top: 12px; left: 0; height: 4px; border-radius: 2px; opacity: 0.85;
  }
  .cat-bar-med {
    position: absolute; top: -3px; bottom: -3px; width: 2px; background: #a1a1aa; opacity: 0.7;
    pointer-events: none;
  }
  .miss-chip {
    display: inline-flex; align-items: center; gap: 6px; padding: 5px 9px; border-radius: 5px;
    background: var(--bg); border: 1px solid var(--border); color: var(--text); font-size: 12px;
    cursor: pointer; transition: border-color .15s, background .15s;
  }
  .miss-chip:hover { border-color: var(--border-hi); background: var(--surface-2); }

  /* Model Picker Dropdown */
  .picker-wrap { position: relative; display: inline-block; }
  .picker-btn {
    display: inline-flex; align-items: center; justify-content: space-between; gap: 10px;
    min-width: 190px; background: var(--bg); color: var(--text);
    border: 1px solid var(--border); border-radius: 5px;
    padding: 6px 11px; font-size: 12.5px; font-weight: 500; cursor: pointer;
    font-variant-numeric: tabular-nums;
  }
  .picker-btn:hover { border-color: var(--border-hi); background: var(--surface-2); }
  .picker-pop {
    display: none; position: absolute; right: 0; top: calc(100% + 6px); z-index: 45;
    width: 310px; background: #0d0d0f; border: 1px solid var(--border-hi); border-radius: 7px;
    box-shadow: 0 14px 36px rgba(0,0,0,0.75); overflow: hidden;
  }
  .picker-pop.open { display: block; }
  .picker-search-wrap { padding: 8px; border-bottom: 1px solid var(--border); }
  .picker-search {
    width: 100%; background: var(--bg); color: var(--text);
    border: 1px solid var(--border); border-radius: 5px;
    padding: 6px 9px; font-size: 12.5px; outline: none;
  }
  .picker-search:focus { border-color: var(--border-hi); }
  .picker-list { max-height: 360px; overflow-y: auto; padding: 6px 0; scrollbar-width: thin; scrollbar-color: var(--border-hi) transparent; }
  .picker-co {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 6px 10px; font-size: 11px; font-weight: 600; text-transform: uppercase;
    letter-spacing: 0.05em; color: var(--muted); cursor: pointer; user-select: none;
    border-top: 1px solid #1a1a1e; margin-top: 4px;
  }
  .picker-co:first-child { border-top: 0; margin-top: 0; }
  .picker-co:hover { background: var(--surface-2); color: var(--text); }
  .picker-row {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 5px 10px 5px 14px; font-size: 12.5px; color: var(--text);
    cursor: pointer; user-select: none;
  }
  .picker-row:hover { background: var(--surface-2); }
  .picker-row.effort { padding-left: 34px; font-size: 12px; color: var(--muted); }
  .picker-row.effort:hover { color: var(--text); }
  .picker-row label, .picker-co label { display: flex; align-items: center; gap: 7px; cursor: pointer; flex: 1; min-width: 0; }
  .picker-row input[type=checkbox], .picker-co input[type=checkbox] { accent-color: var(--text); margin: 0; cursor: pointer; flex-shrink: 0; }
  .picker-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .picker-score { font-size: 11.5px; color: var(--dim); font-variant-numeric: tabular-nums; flex-shrink: 0; }
  .picker-foot {
    display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px;
    padding: 8px; border-top: 1px solid var(--border); background: var(--surface);
  }
  .picker-foot button {
    background: var(--bg); color: var(--muted); border: 1px solid var(--border);
    border-radius: 4px; padding: 5px 6px; font-size: 11.5px; font-weight: 500; cursor: pointer;
  }
  .picker-foot button:hover { color: var(--text); border-color: var(--border-hi); }

  /* Legends */
  .chart-head {
    display: flex; align-items: flex-start; justify-content: space-between; gap: 14px;
    flex-wrap: wrap; margin-bottom: 10px;
  }
  .legend-row {
    display: flex; align-items: center; gap: 14px; flex-wrap: wrap;
    font-size: 12px; color: var(--muted); margin: 0 0 12px;
  }
  .legend-item { display: inline-flex; align-items: center; gap: 6px; }
  .legend-dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
  .legend-sq { width: 11px; height: 11px; border-radius: 2px; display: inline-block; flex-shrink: 0; }
  .legend-dash { width: 16px; height: 0; border-top: 2px dotted #a1a1aa; display: inline-block; }
  .eff-switch { display: inline-flex; align-items: center; gap: 4px; }
  .eff-pill {
    background: var(--bg); color: var(--muted); border: 1px solid var(--border); border-radius: 4px;
    padding: 3px 8px; font-family: var(--mono); font-size: 11px; cursor: pointer;
  }
  .eff-pill:hover { color: var(--text); border-color: var(--border-hi); }
  .eff-pill.active { background: var(--surface-2); color: var(--text); border-color: var(--border-hi); font-weight: 600; }
</style>
</head>
<body>
<header class="topbar">
  <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;">
    <a class="brand" href="#overview" onclick="setTab('overview')">DiscordBench</a>
    <div class="suite-pills" title="Benchmark version">
      <button class="suite-btn active" data-suite="v2" onclick="setSuite('v2')">v2.0</button>
      <button class="suite-btn" data-suite="v1" onclick="setSuite('v1')">v1.0</button>
    </div>
    <nav class="nav-tabs">
      <button class="nav-btn active" data-tab="overview" onclick="setTab('overview')">Overview</button>
      <button class="nav-btn" data-tab="categories" onclick="setTab('categories')">Categories</button>
      <button class="nav-btn" data-tab="inspector" onclick="setTab('inspector')">Task Inspector</button>
      <button class="nav-btn" data-tab="arena" onclick="setTab('arena')">Blind A/B Arena</button>
    </nav>
  </div>
  <div class="top-actions">
    <label class="toggle-pill" title="Include partial and older runs">
      <input type="checkbox" id="includePartial" onchange="renderAll()" />
      Partial &amp; history
    </label>
    <button class="btn-ghost" onclick="loadData()">Refresh</button>
  </div>
</header>

<main>
  <!-- OVERVIEW TAB -->
  <section id="view-overview" class="view active">
    <div class="hero">
      <div>
        <h1>DiscordBench</h1>
        <p id="heroSub">30 hard-gated Discord tasks at <code style="color:var(--text)">low</code> reasoning effort.</p>
      </div>
      <div class="hero-stats" id="heroStats"></div>
    </div>

    <div class="pill-bar">
      <div class="seg-group" id="catPills"></div>
      <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
        <span style="font-size:12px;color:var(--dim);">Suite <b id="suiteBadge" style="color:var(--text)">v2.0</b> · Judge <b style="color:var(--text)">gpt-6.2-sol</b></span>
        <div class="picker-wrap" id="modelPickerWrap">
          <button class="picker-btn" id="modelPickerBtn" type="button" onclick="togglePicker(event)">
            <span id="modelPickerLabel">All models</span>
            <span style="color:var(--dim);font-size:11px;">↕</span>
          </button>
          <div class="picker-pop" id="modelPickerPop" onclick="event.stopPropagation()">
            <div class="picker-search-wrap">
              <input class="picker-search" id="pickerSearch" placeholder="Search models or labs..." oninput="renderPickerList()" />
            </div>
            <div class="picker-list" id="pickerList"></div>
            <div class="picker-foot">
              <button type="button" onclick="pickerAction('clear')">Clear</button>
              <button type="button" onclick="pickerAction('all')">Select all</button>
              <button type="button" onclick="pickerAction('top10')">Top 10</button>
              <button type="button" onclick="pickerAction('reset')">Reset</button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="chart-head">
        <div>
          <div class="card-title"><span id="scoreCardTitle">Discord Score</span></div>
          <div class="card-sub" style="margin-bottom:0;">0–100 · higher is better</div>
        </div>
      </div>
      <div class="chart-wrap" id="chartScore"></div>
    </div>

    <div class="card section-gap">
      <div class="chart-head">
        <div>
          <div class="card-title">Cost per 100 Turns</div>
          <div class="card-sub" style="margin-bottom:0;">Estimated USD per 100 Discord turns, segmented by token type · lower is better</div>
        </div>
      </div>
      <div class="legend-row" id="costLegend">
        <span class="legend-item"><span class="legend-dot" style="background:#e4e4e7;opacity:0.96"></span>Answer</span>
        <span class="legend-item"><span class="legend-dot" style="background:#e4e4e7;opacity:0.70"></span>Reasoning</span>
        <span class="legend-item"><span class="legend-dot" style="background:#e4e4e7;opacity:0.46"></span>Cache Hit</span>
        <span class="legend-item"><span class="legend-dot" style="background:#e4e4e7;opacity:0.26"></span>Input</span>
      </div>
      <div class="chart-wrap" id="chartCost"></div>
    </div>

    <div class="card section-gap">
      <div class="chart-head">
        <div>
          <div class="card-title">Discord Score vs. Cost per 100 Turns</div>
          <div class="card-sub" style="margin-bottom:0;">Higher score and lower cost toward top-left</div>
        </div>
      </div>
      <div class="legend-row" style="margin-bottom:8px;">
        <span class="legend-item"><span class="legend-sq" style="background:rgba(34,197,94,0.16);border:1px solid rgba(34,197,94,0.45)"></span>Most attractive quadrant</span>
        <span class="legend-item"><span class="legend-dash"></span>Pareto line</span>
      </div>
      <div class="legend-row" id="scatterLabLegend" style="gap:8px 14px;"></div>
      <div class="chart-wrap" id="chartScatter"></div>
    </div>

    <div class="card section-gap">
      <div class="chart-head">
        <div>
          <div class="card-title">Time per Task</div>
          <div class="card-sub" style="margin-bottom:0;">Mean wall-clock seconds per Discord task · lower is better</div>
        </div>
      </div>
      <div class="chart-wrap" id="chartTime"></div>
    </div>

    <div class="card section-gap">
      <div class="card-title" style="margin-bottom:10px;">Leaderboard</div>
      <div class="filter-row">
        <input class="input" id="fSearch" placeholder="Filter model..." oninput="renderTable()" style="width:180px" />
        <select id="fLab" onchange="renderTable()"><option value="">All labs</option></select>
        <input class="input" id="fMaxCost" type="number" step="0.01" placeholder="Max $/100t" oninput="renderTable()" style="width:120px" />
        <input class="input" id="fMaxSec" type="number" step="0.5" placeholder="Max sec/task" oninput="renderTable()" style="width:130px" />
      </div>
      <div style="overflow-x:auto;">
        <table>
          <thead id="leaderHead"></thead>
          <tbody id="leaderBody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- CATEGORIES TAB -->
  <section id="view-categories" class="view">
    <div class="hero" style="margin-bottom:16px;">
      <div>
        <h1 style="font-size:32px;">Categories</h1>
        <p>Model scores across all 6 task categories.</p>
      </div>
    </div>
    <div class="pill-bar"><div class="seg-group" id="catPillsWide"></div></div>
    <div class="card">
      <div class="card-title"><span id="wideChartTitle">Overall Discord Score</span></div>
      <div class="card-sub">0–100 · higher is better</div>
      <div class="chart-wrap" id="chartWide"></div>
    </div>
    <div class="card section-gap">
      <div class="card-title" style="margin-bottom:12px;">Category Heatmap</div>
      <div style="overflow-x:auto;">
        <table>
          <thead id="heatmapHead"></thead>
          <tbody id="heatmapBody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- TASK INSPECTOR TAB -->
  <section id="view-inspector" class="view">
    <div class="hero" style="margin-bottom:16px;">
      <div>
        <h1 style="font-size:32px;">Task Inspector</h1>
        <p>Prompts, transcripts, tool calls, hard gates, and judge verdicts.</p>
      </div>
    </div>
    <div class="filter-row">
      <select id="inspModel" onchange="renderInspector()"></select>
      <select id="inspCat" onchange="renderInspector()"></select>
      <select id="inspStatus" onchange="renderInspector()">
        <option value="all">All results</option>
        <option value="gate_fail">Hard Gate Failed</option>
        <option value="miss">Failed / Partial (&lt;80)</option>
        <option value="pass">Passed (&ge;80)</option>
      </select>
    </div>
    <div id="inspList"></div>
  </section>

  <!-- BLIND A/B ARENA TAB -->
  <section id="view-arena" class="view">
    <div class="hero" style="margin-bottom:16px;">
      <div>
        <h1 style="font-size:32px;">Blind A/B Arena</h1>
        <p>Blind side-by-side comparison. Votes update <b>A/B Win%</b> on the leaderboard.</p>
      </div>
    </div>
    <div class="filter-row">
      <select id="arenaA"></select>
      <span style="color:var(--muted)">vs</span>
      <select id="arenaB"></select>
      <button class="btn-primary" onclick="startArena()">Start Match</button>
      <button class="btn-ghost" onclick="toggleReveal()">Reveal Names</button>
      <span id="arenaProg" style="margin-left:auto;color:var(--muted);font-size:13px;"></span>
    </div>
    <div id="arenaBody"></div>
  </section>

  <!-- MODEL DETAIL VIEW -->
  <section id="view-model" class="view">
    <div id="modelDetailRoot"></div>
  </section>
</main>

<div class="tooltip" id="tip"></div>

<script>
let activeSuite = 'v2';
let DATA = { suite: 'v2', suite_label: 'v2.0', subtitle: '', categories: [], runs: [], human_stats: {}, vote_count: 0 };
let activeCat = 'overall';
let sortKey = 'overall_score';
let sortDir = -1;
let arenaDeck = [], arenaIdx = 0, arenaRevealed = false, arenaVotes = [];
let activeModelFile = null;
let compareModelFile = '';
let selectedFiles = new Set();
let pickerCustomized = false;

function esc(s) {
  return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function effortTitle(eff) {
  const e = String(eff || 'none').toLowerCase();
  return e.charAt(0).toUpperCase() + e.slice(1);
}

function setTab(tab, skipHash) {
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + tab));
  if (!skipHash) window.location.hash = tab;
}

function setSuite(suite) {
  activeSuite = suite;
  activeCat = 'overall';
  arenaDeck = [];
  compareModelFile = '';
  pickerCustomized = false;
  selectedFiles = new Set();
  document.querySelectorAll('.suite-btn').forEach(b => b.classList.toggle('active', b.dataset.suite === suite));
  loadData();
}

function getPoolRuns() {
  const includePartial = document.getElementById('includePartial').checked;
  if (includePartial) return DATA.runs.slice();
  const groups = new Map();
  for (const r of DATA.runs) {
    if (!r.is_full) continue;
    const dedupKey = `${r.model_key}::${(r.reasoning_effort || 'none').toLowerCase()}`;
    if (!groups.has(dedupKey)) groups.set(dedupKey, []);
    groups.get(dedupKey).push(r);
  }
  const out = [];
  for (const trials of groups.values()) {
    if (trials.length === 1) {
      out.push({ ...trials[0], trial_count: 1, score_std: null });
      continue;
    }
    const n = trials.length;
    const scores = trials.map(t => Number(t.overall_score || 0));
    const meanScore = scores.reduce((a, b) => a + b, 0) / n;
    const scoreStd = Math.sqrt(scores.reduce((a, s) => a + (s - meanScore) ** 2, 0) / n);
    const avgOf = fn => {
      const vals = trials.map(fn).filter(v => v != null && !isNaN(v));
      return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
    };
    const catScores = {};
    for (const c of (DATA.categories || [])) {
      const v = avgOf(t => (t.category_scores || {})[c.id]);
      if (v != null) catScores[c.id] = Number(v.toFixed(1));
    }
    out.push({
      ...trials[0],
      trial_count: n,
      overall_score: Number(meanScore.toFixed(1)),
      score_std: Number(scoreStd.toFixed(1)),
      gate_pass_rate: avgOf(t => t.gate_pass_rate) != null ? Number(avgOf(t => t.gate_pass_rate).toFixed(1)) : null,
      judge_agreement_pct: avgOf(t => t.judge_agreement_pct) != null ? Number(avgOf(t => t.judge_agreement_pct).toFixed(1)) : null,
      category_scores: catScores,
      avg_latency_ms: Math.round(avgOf(t => t.avg_latency_ms) || 0),
      cost_per_100_turns_usd: Number((avgOf(t => t.cost_per_100_turns_usd) || 0).toFixed(4)),
      reasoning_pct: Number((avgOf(t => t.reasoning_pct) || 0).toFixed(1)),
      fallbacks_or_errors: Math.round(avgOf(t => t.fallbacks_or_errors) || 0),
    });
  }
  return out;
}

function getMultiEffortKeys(pool) {
  const counts = {};
  for (const r of pool) {
    const eff = (r.reasoning_effort || 'none').toLowerCase();
    if (!counts[r.model_key]) counts[r.model_key] = new Set();
    counts[r.model_key].add(eff);
  }
  const multi = new Set();
  for (const [k, set] of Object.entries(counts)) {
    if (set.size > 1) multi.add(k);
  }
  return multi;
}

function runLabel(r, multiKeys) {
  const eff = (r.reasoning_effort || 'none').toLowerCase();
  if (multiKeys && multiKeys.has(r.model_key) && eff !== 'none' && eff !== 'auto') {
    return `${r.model_key} (${eff})`;
  }
  return r.model_key;
}

function syncPickerSelection() {
  const pool = getPoolRuns();
  if (!pickerCustomized) {
    selectedFiles = new Set(pool.map(r => r.file_name));
  } else {
    const valid = new Set(pool.map(r => r.file_name));
    selectedFiles = new Set([...selectedFiles].filter(fn => valid.has(fn)));
  }
}

function getActiveRuns() {
  const pool = getPoolRuns();
  if (!pickerCustomized) return pool;
  return pool.filter(r => selectedFiles.has(r.file_name));
}

function togglePicker(evt) {
  if (evt) evt.stopPropagation();
  const pop = document.getElementById('modelPickerPop');
  const opening = !pop.classList.contains('open');
  pop.classList.toggle('open', opening);
  if (opening) {
    renderPickerList();
    const inp = document.getElementById('pickerSearch');
    if (inp) inp.focus();
  }
}

document.addEventListener('click', e => {
  const wrap = document.getElementById('modelPickerWrap');
  const pop = document.getElementById('modelPickerPop');
  if (wrap && pop && pop.classList.contains('open') && !wrap.contains(e.target)) {
    pop.classList.remove('open');
  }
});

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    const pop = document.getElementById('modelPickerPop');
    if (pop) pop.classList.remove('open');
  }
});

function updatePickerButton() {
  const pool = getPoolRuns();
  const selCount = pool.filter(r => selectedFiles.has(r.file_name)).length;
  const lbl = document.getElementById('modelPickerLabel');
  if (lbl) lbl.textContent = `${selCount} of ${pool.length} models`;
}

function renderPickerList() {
  const pool = getPoolRuns();
  const q = (document.getElementById('pickerSearch')?.value || '').trim().toLowerCase();
  const listEl = document.getElementById('pickerList');
  if (!listEl) return;

  // Group: Company -> Model -> Efforts (ordered by Discord Score desc at every level)
  const byLab = {};
  for (const r of pool) {
    const lab = r.lab || 'Other';
    if (!byLab[lab]) byLab[lab] = { lab, color: r.color, models: {} };
    if (!byLab[lab].models[r.model_key]) {
      byLab[lab].models[r.model_key] = { model_key: r.model_key, color: r.color, runs: [] };
    }
    byLab[lab].models[r.model_key].runs.push(r);
  }

  const labGroups = Object.values(byLab).map(lg => {
    const models = Object.values(lg.models).map(mg => {
      mg.runs.sort((a, b) => (b.overall_score - a.overall_score) || a.file_name.localeCompare(b.file_name));
      mg.maxScore = Math.max(...mg.runs.map(r => r.overall_score));
      return mg;
    }).sort((a, b) => b.maxScore - a.maxScore);
    lg.modelsArr = models;
    lg.maxScore = Math.max(...models.map(m => m.maxScore));
    return lg;
  }).sort((a, b) => b.maxScore - a.maxScore);

  let html = '';
  for (const lg of labGroups) {
    const matchingModels = lg.modelsArr.filter(mg => {
      if (!q) return true;
      if (lg.lab.toLowerCase().includes(q) || mg.model_key.toLowerCase().includes(q)) return true;
      return mg.runs.some(r => String(r.reasoning_effort || '').toLowerCase().includes(q));
    });
    if (!matchingModels.length) continue;

    const labFiles = matchingModels.flatMap(m => m.runs.map(r => r.file_name));
    const labSelCount = labFiles.filter(fn => selectedFiles.has(fn)).length;
    const labChecked = labSelCount === labFiles.length ? 'checked' : '';
    const labIndet = (labSelCount > 0 && labSelCount < labFiles.length) ? 'data-indet="1"' : '';
    html += `<div class="picker-co">
      <label>
        <input type="checkbox" ${labChecked} ${labIndet} onchange="toggleLabGroup('${esc(lg.lab)}', this.checked)" />
        <span class="lab-dot" style="background:${lg.color};margin-right:2px;"></span>
        <span>${esc(lg.lab)}</span>
      </label>
      <span class="picker-score">${labSelCount}/${labFiles.length}</span>
    </div>`;

    for (const mg of matchingModels) {
      if (mg.runs.length > 1) {
        const mFiles = mg.runs.map(r => r.file_name);
        const mSel = mFiles.filter(fn => selectedFiles.has(fn)).length;
        const mChecked = mSel === mFiles.length ? 'checked' : '';
        const mIndet = (mSel > 0 && mSel < mFiles.length) ? 'data-indet="1"' : '';
        html += `<div class="picker-row">
          <label>
            <input type="checkbox" ${mChecked} ${mIndet} onchange="toggleModelGroup('${esc(mg.model_key)}', this.checked)" />
            <span class="picker-name"><b>${esc(mg.model_key)}</b></span>
          </label>
          <span class="picker-score">${mg.maxScore.toFixed(1)}</span>
        </div>`;
        for (const r of mg.runs) {
          const checked = selectedFiles.has(r.file_name) ? 'checked' : '';
          const eff = effortTitle(r.reasoning_effort || 'none');
          html += `<div class="picker-row effort">
            <label>
              <input type="checkbox" ${checked} onchange="togglePickerFile('${esc(r.file_name)}', this.checked)" />
              <span class="picker-name">${esc(eff)}</span>
            </label>
            <span class="picker-score">${r.overall_score.toFixed(1)}</span>
          </div>`;
        }
      } else {
        const r = mg.runs[0];
        const checked = selectedFiles.has(r.file_name) ? 'checked' : '';
        html += `<div class="picker-row">
          <label>
            <input type="checkbox" ${checked} onchange="togglePickerFile('${esc(r.file_name)}', this.checked)" />
            <span class="picker-name">${esc(r.model_key)}</span>
          </label>
          <span class="picker-score">${r.overall_score.toFixed(1)}</span>
        </div>`;
      }
    }
  }
  listEl.innerHTML = html || '<div style="padding:16px;text-align:center;color:var(--dim);font-size:12px;">No matching models.</div>';
  listEl.querySelectorAll('input[data-indet="1"]').forEach(el => { el.indeterminate = true; });
}

function togglePickerFile(fileName, checked) {
  pickerCustomized = true;
  if (checked) selectedFiles.add(fileName);
  else selectedFiles.delete(fileName);
  renderPickerList();
  renderAll();
}

function toggleModelGroup(modelKey, checked) {
  pickerCustomized = true;
  for (const r of getPoolRuns()) {
    if (r.model_key !== modelKey) continue;
    if (checked) selectedFiles.add(r.file_name);
    else selectedFiles.delete(r.file_name);
  }
  renderPickerList();
  renderAll();
}

function toggleLabGroup(labName, checked) {
  pickerCustomized = true;
  for (const r of getPoolRuns()) {
    if ((r.lab || 'Other') !== labName) continue;
    if (checked) selectedFiles.add(r.file_name);
    else selectedFiles.delete(r.file_name);
  }
  renderPickerList();
  renderAll();
}

function pickerAction(action) {
  const pool = getPoolRuns();
  if (action === 'clear') {
    pickerCustomized = true;
    selectedFiles = new Set();
  } else if (action === 'all' || action === 'reset') {
    pickerCustomized = false;
    selectedFiles = new Set(pool.map(r => r.file_name));
  } else if (action === 'top10') {
    pickerCustomized = true;
    const top = pool.slice().sort((a, b) => b.overall_score - a.overall_score).slice(0, 10);
    selectedFiles = new Set(top.map(r => r.file_name));
  }
  renderPickerList();
  renderAll();
}

function scoreFor(run, cat) {
  if (cat === 'overall') return Number(run.overall_score || 0);
  const v = (run.category_scores || {})[cat];
  return v == null ? null : Number(v);
}

function showTip(evt, html) {
  const t = document.getElementById('tip');
  t.innerHTML = html;
  t.style.display = 'block';
  t.style.left = Math.min(window.innerWidth - 260, evt.clientX + 14) + 'px';
  t.style.top = Math.max(10, evt.clientY - 12) + 'px';
}
function hideTip() { document.getElementById('tip').style.display = 'none'; }

function renderUiPreviewHtml(uiPreview) {
  if (!uiPreview) return '';
  const emb = uiPreview.embed || {};
  const imgUrl = (emb.image && emb.image.url) ? `<div style="font-size:11px;color:#93c5fd;margin-top:4px;">Image: ${esc(emb.image.url)}</div>` : '';
  const fields = (emb.fields || []).map(f => `<div style="margin-top:4px;"><b>${esc(f.name)}:</b> ${esc(f.value)}</div>`).join('');
  const comps = (uiPreview.components || []).map(c => {
    if (c.type === 'select') {
      const opts = (c.options || []).join(', ');
      return `<span class="btn-pill">▾ ${esc(c.placeholder || 'Select')}: [${esc(opts)}]</span>`;
    }
    return `<span class="btn-pill">${esc(c.emoji || '')} ${esc(c.label || c.type)}</span>`;
  }).join('');
  return `<div class="embed-box"><b>${esc(emb.title || 'Embed')}</b><div>${esc(emb.description || '')}</div>${fields}${imgUrl}<div>${comps}</div></div>`;
}

function _barTextColor(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || ''));
  if (!m) return '#fafafa';
  const n = parseInt(m[1], 16);
  const chan = v => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  };
  const lum = 0.2126 * chan((n >> 16) & 255) + 0.7152 * chan((n >> 8) & 255) + 0.0722 * chan(n & 255);
  return lum > 0.22 ? '#0b0b0c' : '#fafafa';
}

function renderBarChart(containerId, items, opts) {
  const el = document.getElementById(containerId);
  if (!items.length) {
    el.innerHTML = '<div style="color:var(--dim);font-size:13px;padding:30px 0;text-align:center;">No models selected.</div>';
    return;
  }
  const topPad = 24;
  const plotH = opts.plotH || 170;
  const gap = opts.gap || 10;
  const valFont = opts.valFont || 11;
  const maxFmtLen = Math.max(...items.map(d => String(d.fmt || '').length), 2);
  const minBarForVal = Math.ceil(maxFmtLen * (valFont * 0.66)) + 14;
  const availW = Math.max(opts.minWidth || 960, (el.clientWidth || 1280) - 8);
  const idealBarW = Math.floor((availW - 140) / Math.max(1, items.length)) - gap;
  const barW = Math.max(opts.barW || 36, minBarForVal, Math.min(opts.maxBarW || 54, idealBarW));

  const labelFont = 10.5;
  const cosA = Math.cos(40 * Math.PI / 180);
  const sinA = Math.sin(40 * Math.PI / 180);
  let minLeftReach = 0;
  let maxDrop = 0;
  items.forEach((d, i) => {
    const lblPx = String(d.shortLabel || '').length * (labelFont * 0.59);
    const leftEdge = (i * (barW + gap) + barW / 2) - lblPx * cosA;
    if (leftEdge < minLeftReach) minLeftReach = leftEdge;
    const drop = lblPx * sinA;
    if (drop > maxDrop) maxDrop = drop;
  });
  const leftPad = Math.max(18, Math.ceil(-minLeftReach) + 12);
  const rightPad = 16;
  const botPad = Math.max(76, Math.ceil(maxDrop) + 22);
  const height = topPad + plotH + botPad;
  const contentW = leftPad + rightPad + items.length * barW + Math.max(0, items.length - 1) * gap;
  const width = Math.max(availW, contentW);
  const maxVal = opts.maxVal || Math.max(...items.map(d => d.val), 1e-6) * 1.12;

  let bars = '';
  for (let i = 1; i <= 3; i++) {
    const gy = topPad + plotH * (1 - i / 3);
    bars += `<line x1="${leftPad}" y1="${gy}" x2="${width - rightPad}" y2="${gy}" stroke="#202024" stroke-dasharray="2 4" />`;
  }
  bars += `<line x1="${leftPad}" y1="${topPad + plotH}" x2="${width - rightPad}" y2="${topPad + plotH}" stroke="#2c2c32" />`;

  items.forEach((d, i) => {
    const x = leftPad + i * (barW + gap);
    const bh = Math.max(4, (d.val / maxVal) * plotH);
    const y = topPad + (plotH - bh);
    const insideText = bh >= 22;
    const textFill = insideText ? _barTextColor(d.color) : '#d4d4d8';
    const valY = insideText ? (y + bh / 2) : (y - 6);
    const baseline = insideText ? 'central' : 'auto';
    const labelX = x + barW / 2;
    const labelY = topPad + plotH + 12;
    const tipHtml = esc(`${d.label} (${d.lab}) — ${d.fmt}`).replace(/'/g, '&#39;');
    bars += `
      <g style="cursor:pointer"
         onmousemove="showTip(event, '${tipHtml}')"
         onmouseleave="hideTip()"
         onclick="openModelDetail('${esc(d.fileName)}')">
        <rect x="${x}" y="${y}" width="${barW}" height="${bh}" rx="3" fill="${d.color}" opacity="0.94" />
        <text x="${labelX}" y="${valY}" text-anchor="middle" dominant-baseline="${baseline}" font-size="${valFont}" font-weight="600" style="font-variant-numeric:tabular-nums" fill="${textFill}">${esc(d.fmt)}</text>
        <text x="${labelX}" y="${labelY}" text-anchor="end" font-size="${labelFont}" fill="#d4d4d8" transform="rotate(-40 ${labelX} ${labelY})">${esc(d.shortLabel)}</text>
      </g>`;
  });

  el.innerHTML = `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">${bars}</svg>`;
}

function renderCostChart(containerId, items) {
  const el = document.getElementById(containerId);
  if (!items.length) {
    el.innerHTML = '<div style="color:var(--dim);font-size:13px;padding:30px 0;text-align:center;">No models selected.</div>';
    return;
  }
  const topPad = 28;
  const plotH = 185;
  const gap = 10;
  const valFont = 10.5;
  const maxFmtLen = Math.max(...items.map(d => String(d.fmt || '').length), 4);
  const minBarForVal = Math.ceil(maxFmtLen * (valFont * 0.66)) + 10;
  const availW = Math.max(960, (el.clientWidth || 1280) - 8);
  const idealBarW = Math.floor((availW - 140) / Math.max(1, items.length)) - gap;
  const barW = Math.max(44, minBarForVal, Math.min(56, idealBarW));

  const labelFont = 10.5;
  const cosA = Math.cos(40 * Math.PI / 180);
  const sinA = Math.sin(40 * Math.PI / 180);
  let minLeftReach = 0;
  let maxDrop = 0;
  items.forEach((d, i) => {
    const lblPx = String(d.shortLabel || '').length * (labelFont * 0.59);
    const leftEdge = (i * (barW + gap) + barW / 2) - lblPx * cosA;
    if (leftEdge < minLeftReach) minLeftReach = leftEdge;
    const drop = lblPx * sinA;
    if (drop > maxDrop) maxDrop = drop;
  });
  const leftPad = Math.max(18, Math.ceil(-minLeftReach) + 12);
  const rightPad = 16;
  const botPad = Math.max(76, Math.ceil(maxDrop) + 22);
  const height = topPad + plotH + botPad;
  const contentW = leftPad + rightPad + items.length * barW + Math.max(0, items.length - 1) * gap;
  const width = Math.max(availW, contentW);
  const maxVal = Math.max(...items.map(d => d.val), 1e-6) * 1.14;

  let svg = '';
  for (let i = 1; i <= 3; i++) {
    const gy = topPad + plotH * (1 - i / 3);
    svg += `<line x1="${leftPad}" y1="${gy}" x2="${width - rightPad}" y2="${gy}" stroke="#202024" stroke-dasharray="2 4" />`;
  }
  svg += `<line x1="${leftPad}" y1="${topPad + plotH}" x2="${width - rightPad}" y2="${topPad + plotH}" stroke="#2c2c32" />`;

  const segDefs = [
    ['input', 'Input', 0.28],
    ['cache_hit', 'Cache Hit', 0.48],
    ['reasoning', 'Reasoning', 0.72],
    ['answer', 'Answer', 0.96],
  ];

  items.forEach((d, i) => {
    const x = leftPad + i * (barW + gap);
    const totalH = Math.max(4, (d.val / maxVal) * plotH);
    const topY = topPad + (plotH - totalH);
    const labelX = x + barW / 2;
    const labelY = topPad + plotH + 12;

    let barShapes = '';
    const bd = d.breakdown;
    let tipLines = [`<b>${esc(d.label)}</b> (${esc(d.lab)}) · ${esc(d.fmt)}/100t`];
    if (bd && d.val > 0) {
      let curBottom = topPad + plotH;
      const activeSegs = segDefs.filter(([k]) => Number(bd[k] || 0) > 0);
      activeSegs.forEach(([k, name, op], sIdx) => {
        const segVal = Number(bd[k] || 0);
        const isLast = sIdx === activeSegs.length - 1;
        const segH = isLast ? Math.max(1, curBottom - topY) : Math.max(1, (segVal / d.val) * totalH);
        const sy = curBottom - segH;
        const rx = isLast ? 3 : 0;
        barShapes += `<rect x="${x}" y="${sy}" width="${barW}" height="${segH}" rx="${rx}" fill="${d.color}" opacity="${op}" />`;
        if (sIdx > 0) {
          barShapes += `<line x1="${x}" y1="${curBottom}" x2="${x + barW}" y2="${curBottom}" stroke="#0b0b0c" stroke-width="0.9" />`;
        }
        curBottom = sy;
      });
      for (const [k, name] of segDefs.slice().reverse()) {
        const v = Number(bd[k] || 0);
        if (v > 0.00005) tipLines.push(`${name}: $${v.toFixed(3)} (${Math.round(100 * v / d.val)}%)`);
      }
    } else {
      barShapes = `<rect x="${x}" y="${topY}" width="${barW}" height="${totalH}" rx="3" fill="${d.color}" opacity="0.92" />`;
    }

    const tipHtml = tipLines.join('<br>').replace(/'/g, '&#39;');
    svg += `
      <g style="cursor:pointer"
         onmousemove="showTip(event, '${tipHtml}')"
         onmouseleave="hideTip()"
         onclick="openModelDetail('${esc(d.fileName)}')">
        ${barShapes}
        <text x="${labelX}" y="${topY - 7}" text-anchor="middle" font-size="${valFont}" font-weight="600" style="font-variant-numeric:tabular-nums" fill="#e4e4e7">${esc(d.fmt)}</text>
        <text x="${labelX}" y="${labelY}" text-anchor="end" font-size="${labelFont}" fill="#d4d4d8" transform="rotate(-40 ${labelX} ${labelY})">${esc(d.shortLabel)}</text>
      </g>`;
  });

  el.innerHTML = `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">${svg}</svg>`;
}

function renderScatter(runs, multiKeys) {
  const el = document.getElementById('chartScatter');
  const legEl = document.getElementById('scatterLabLegend');
  if (!runs.length) {
    el.innerHTML = '<div style="color:var(--dim);font-size:13px;padding:30px 0;text-align:center;">No models selected.</div>';
    if (legEl) legEl.innerHTML = '';
    return;
  }

  // Lab legend row ordered by best score per lab
  if (legEl) {
    const labSeen = new Map();
    for (const r of runs.slice().sort((a, b) => b.overall_score - a.overall_score)) {
      if (!labSeen.has(r.lab)) labSeen.set(r.lab, r.color);
    }
    legEl.innerHTML = [...labSeen.entries()].map(([lab, col]) =>
      `<span class="legend-item"><span class="legend-dot" style="background:${col}"></span>${esc(lab)}</span>`
    ).join('');
  }

  const W = 1200, H = 360, padL = 52, padR = 32, padT = 20, padB = 50;
  const pW = W - padL - padR, pH = H - padT - padB;
  const costs = runs.map(r => Math.max(0.001, Number(r.cost_per_100_turns_usd || 0.001)));
  const minC = Math.min(...costs) * 0.72, maxC = Math.max(...costs) * 1.28;
  const minS = Math.max(0, Math.min(...runs.map(r => r.overall_score)) - 8);
  const maxS = 100;

  const xOf = c => padL + ((Math.log10(c) - Math.log10(minC)) / Math.max(0.01, Math.log10(maxC) - Math.log10(minC))) * pW;
  const yOf = s => padT + (1 - (s - minS) / Math.max(1, maxS - minS)) * pH;

  const medCost = _median(costs);
  const medScore = _median(runs.map(r => r.overall_score));

  const sorted = runs.slice().sort((a, b) => a.cost_per_100_turns_usd - b.cost_per_100_turns_usd);
  const frontier = [];
  let best = -1;
  for (const r of sorted) {
    if (r.overall_score > best) { frontier.push(r); best = r.overall_score; }
  }

  let svg = '';
  // Most attractive quadrant (top-left: above median score & below median cost)
  if (medCost != null && medScore != null && runs.length >= 2) {
    const qx = padL;
    const qy = padT;
    const qw = Math.max(0, xOf(medCost) - padL);
    const qh = Math.max(0, yOf(medScore) - padT);
    svg += `<rect x="${qx}" y="${qy}" width="${qw}" height="${qh}" fill="#22c55e" fill-opacity="0.085" />`;
    svg += `<line x1="${qx + qw}" y1="${qy}" x2="${qx + qw}" y2="${qy + qh}" stroke="#22c55e" stroke-opacity="0.22" stroke-dasharray="3 3" />`;
    svg += `<line x1="${qx}" y1="${qy + qh}" x2="${qx + qw}" y2="${qy + qh}" stroke="#22c55e" stroke-opacity="0.22" stroke-dasharray="3 3" />`;
  }

  for (let i = 0; i <= 4; i++) {
    const s = minS + (maxS - minS) * (i / 4);
    const y = yOf(s);
    svg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#1d1d21" />`;
    svg += `<text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="11" fill="#71717a">${s.toFixed(0)}</text>`;
  }
  const tickCosts = [0.01, 0.02, 0.03, 0.05, 0.08, 0.1, 0.2, 0.3, 0.5, 0.8, 1, 2].filter(v => v >= minC && v <= maxC);
  let lastTx = -999;
  for (const tc of tickCosts) {
    const tx = xOf(tc);
    if (tx - lastTx < 48) continue;
    lastTx = tx;
    svg += `<line x1="${tx}" y1="${padT}" x2="${tx}" y2="${H - padB}" stroke="#18181c" stroke-dasharray="2 4" />`;
    svg += `<text x="${tx}" y="${H - padB + 16}" text-anchor="middle" font-size="10.5" fill="#71717a">$${tc >= 1 ? tc.toFixed(0) : tc.toFixed(2)}</text>`;
  }
  svg += `<line x1="${padL}" y1="${H - padB}" x2="${W - padR}" y2="${H - padB}" stroke="#2c2c32" />`;
  svg += `<text x="${padL + pW/2}" y="${H - 8}" text-anchor="middle" font-size="11" fill="#a1a1aa">Cost per 100 turns (USD, log scale)</text>`;
  svg += `<text x="14" y="${padT + pH/2}" text-anchor="middle" font-size="11" fill="#a1a1aa" transform="rotate(-90 14 ${padT + pH/2})">Discord Score</text>`;

  if (frontier.length >= 2) {
    const fPts = frontier.map(r => `${xOf(Math.max(0.001, r.cost_per_100_turns_usd))},${yOf(r.overall_score)}`).join(' ');
    svg += `<polyline points="${fPts}" fill="none" stroke="#d4d4d8" stroke-width="1.5" stroke-dasharray="2 4" opacity="0.75" />`;
  }

  const pts = runs.map(r => {
    const lbl = runLabel(r, multiKeys);
    const cx = xOf(Math.max(0.001, r.cost_per_100_turns_usd));
    const cy = yOf(r.overall_score);
    const estW = lbl.length * 6.3 + 12;
    const flip = (cx + 10 + estW) > (W - padR);
    return {
      r, lbl, cx, cy, flip, estW,
      lx: flip ? (cx - 10) : (cx + 10),
      ly: cy,
      boxL: flip ? (cx - 10 - estW) : (cx + 10),
      boxR: flip ? (cx - 10) : (cx + 10 + estW),
    };
  }).sort((a, b) => a.cy - b.cy);

  const placed = [];
  for (const p of pts) {
    for (let iter = 0; iter < 10; iter++) {
      const hit = placed.find(q => !(p.boxR < q.boxL || p.boxL > q.boxR) && Math.abs(p.ly - q.ly) < 14);
      if (!hit) break;
      p.ly = hit.ly + (p.ly >= hit.ly ? 14 : -14);
    }
    p.ly = Math.max(padT + 8, Math.min(H - padB - 6, p.ly));
    placed.push(p);
  }

  for (const p of pts) {
    const r = p.r;
    const gateTxt = r.gate_pass_rate != null ? ` · Gates ${r.gate_pass_rate}%` : '';
    const tip = esc(`${p.lbl}: Score ${r.overall_score}${gateTxt} · $${r.cost_per_100_turns_usd.toFixed(3)}/100t · ${(r.avg_latency_ms/1000).toFixed(1)}s`).replace(/'/g, '&#39;');
    const anchor = p.flip ? 'end' : 'start';
    const leader = Math.abs(p.ly - p.cy) > 5
      ? `<line x1="${p.cx}" y1="${p.cy}" x2="${p.lx}" y2="${p.ly}" stroke="#3f3f46" stroke-width="1" />`
      : '';
    svg += `
      <g style="cursor:pointer" onmousemove="showTip(event,'${tip}')" onmouseleave="hideTip()" onclick="openModelDetail('${esc(r.file_name)}')">
        ${leader}
        <circle cx="${p.cx}" cy="${p.cy}" r="6.5" fill="${r.color}" stroke="#0b0b0c" stroke-width="1.5" />
        <text x="${p.lx}" y="${p.ly}" text-anchor="${anchor}" dominant-baseline="central" font-size="11" fill="#e4e4e7">${esc(p.lbl)}</text>
      </g>`;
  }
  el.innerHTML = `<svg width="100%" viewBox="0 0 ${W} ${H}">${svg}</svg>`;
}

function renderCatPills() {
  const pills = [{ id: 'overall', label: 'Overall' }, ...(DATA.categories || [])];
  const html = pills.map(c =>
    `<button class="seg-btn ${activeCat === c.id ? 'active' : ''}" onclick="setCat('${c.id}')">${esc(c.label)}</button>`
  ).join('');
  document.getElementById('catPills').innerHTML = html;
  document.getElementById('catPillsWide').innerHTML = html;
}

function setCat(cat) { activeCat = cat; renderAll(); }

function sortBy(key) {
  if (sortKey === key) sortDir *= -1;
  else { sortKey = key; sortDir = (key === 'avg_latency_ms' || key === 'cost_per_100_turns_usd' || key === 'fallbacks_or_errors' || key === 'model_key') ? 1 : -1; }
  renderTable();
}

function getValForSort(r, key) {
  if (key.startsWith('cat_')) return (r.category_scores || {})[key.slice(4)] ?? -1;
  if (key === 'human_wr') return (DATA.human_stats[r.model_key] || {}).win_rate ?? -1;
  if (key === 'gate_pass_rate') return r.gate_pass_rate ?? -1;
  return r[key] ?? 0;
}

function renderTableHeaders() {
  const cats = DATA.categories || [];
  const catThs = cats.map(c => `<th class="num" onclick="sortBy('cat_${c.id}')">${esc(c.short)}</th>`).join('');
  const gateTh = activeSuite === 'v2' ? `<th class="num" onclick="sortBy('gate_pass_rate')">Gate%</th>` : '';
  document.getElementById('leaderHead').innerHTML = `<tr>
    <th onclick="sortBy('model_key')">Model</th>
    <th class="num" onclick="sortBy('overall_score')">Score</th>
    ${gateTh}
    ${catThs}
    <th class="num" onclick="sortBy('avg_latency_ms')">Time/Task</th>
    <th class="num" onclick="sortBy('cost_per_100_turns_usd')">$/100t</th>
    <th class="num" onclick="sortBy('reasoning_pct')">Reas%</th>
    <th class="num" onclick="sortBy('human_wr')">A/B Win%</th>
    <th class="num" onclick="sortBy('fallbacks_or_errors')">Err</th>
  </tr>`;

  const hmThs = cats.map(c => `<th class="num">${esc(c.label)}</th>`).join('');
  document.getElementById('heatmapHead').innerHTML = `<tr>
    <th>Model</th>
    <th class="num">Overall</th>
    ${activeSuite === 'v2' ? '<th class="num">Gates</th>' : ''}
    ${hmThs}
  </tr>`;

  const inspCat = document.getElementById('inspCat');
  const prevCat = inspCat.value;
  inspCat.innerHTML = '<option value="">All categories</option>' + cats.map(c => `<option value="${c.id}">${esc(c.label)}</option>`).join('');
  inspCat.value = cats.some(c => c.id === prevCat) ? prevCat : '';
}

function renderTable() {
  const pool = getPoolRuns();
  const multiKeys = getMultiEffortKeys(pool);
  const runs = getActiveRuns();
  const cats = DATA.categories || [];
  const q = (document.getElementById('fSearch').value || '').toLowerCase();
  const lab = document.getElementById('fLab').value;
  const maxCost = parseFloat(document.getElementById('fMaxCost').value);
  const maxSec = parseFloat(document.getElementById('fMaxSec').value);

  const filtered = runs.filter(r => {
    const lbl = runLabel(r, multiKeys).toLowerCase();
    if (q && !lbl.includes(q) && !r.lab.toLowerCase().includes(q)) return false;
    if (lab && r.lab !== lab) return false;
    if (!isNaN(maxCost) && r.cost_per_100_turns_usd > maxCost) return false;
    if (!isNaN(maxSec) && (r.avg_latency_ms / 1000) > maxSec) return false;
    return true;
  }).sort((a, b) => {
    const va = getValForSort(a, sortKey), vb = getValForSort(b, sortKey);
    if (typeof va === 'string') return va.localeCompare(vb) * sortDir;
    return (va - vb) * sortDir;
  });

  const body = document.getElementById('leaderBody');
  body.innerHTML = filtered.map(r => {
    const c = r.category_scores || {};
    const hs = DATA.human_stats[r.model_key];
    const wrStr = hs && hs.win_rate != null ? `${hs.win_rate}% (${hs.total})` : '—';
    const eff = (r.reasoning_effort || 'none').toLowerCase();
    const effBadge = multiKeys.has(r.model_key) && eff !== 'none' && eff !== 'auto'
      ? `<span class="badge" style="margin-left:6px;font-family:var(--mono);font-size:10px;">${esc(eff)}</span>`
      : '';
    const partBadge = r.is_full ? '' : `<span class="badge partial-run">${r.task_count}t</span>`;
    const trialBadge = (r.trial_count || 1) > 1 ? `<span class="badge" style="margin-left:6px;font-family:var(--mono);font-size:10px;" title="Pooled across ${r.trial_count} trials">n=${r.trial_count}</span>` : '';
    const selfBadge = r.self_judged ? `<span class="badge self-judge" title="Model is also on the judge panel">self-judged</span>` : '';
    const agreeTxt = r.judge_agreement_pct != null ? ` · agree ${r.judge_agreement_pct.toFixed(0)}%` : '';
    const sdTxt = r.score_std != null ? `<span style="font-size:11px;color:var(--dim);font-weight:400;"> ±${r.score_std.toFixed(1)}</span>` : '';
    const gateTd = activeSuite === 'v2' ? `<td class="num">${r.gate_pass_rate != null ? r.gate_pass_rate.toFixed(0) + '%' : '—'}</td>` : '';
    const catTds = cats.map(cat => `<td class="num">${c[cat.id] != null ? c[cat.id].toFixed(0) : '—'}</td>`).join('');
    return `<tr onclick="openModelDetail('${esc(r.file_name)}')">
      <td><span class="lab-dot" style="background:${r.color}"></span><b>${esc(r.model_key)}</b>${effBadge}${trialBadge}${partBadge}${selfBadge}<div style="font-size:11px;color:var(--dim);margin-left:16px;">${esc(r.lab)} · ${esc(eff)}${agreeTxt} · ${esc(r.run_ts)}</div></td>
      <td class="num"><b>${r.overall_score.toFixed(1)}</b>${sdTxt}</td>
      ${gateTd}
      ${catTds}
      <td class="num">${(r.avg_latency_ms / 1000).toFixed(1)}s</td>
      <td class="num">$${r.cost_per_100_turns_usd.toFixed(3)}</td>
      <td class="num">${r.reasoning_pct.toFixed(1)}%</td>
      <td class="num">${wrStr}</td>
      <td class="num">${r.fallbacks_or_errors}</td>
    </tr>`;
  }).join('') || '<tr><td colspan="14" style="text-align:center;color:var(--dim);padding:24px;">No runs match the current selection.</td></tr>';
}

function hmCell(v) {
  if (v == null) return '<span style="color:var(--dim)">—</span>';
  const bg = v >= 85 ? '#052e16' : v >= 65 ? '#1c2b12' : v >= 45 ? '#2c1603' : '#2d0a0a';
  const fg = v >= 85 ? '#4ade80' : v >= 65 ? '#a3e635' : v >= 45 ? '#fbbf24' : '#f87171';
  return `<span class="hm" style="background:${bg};color:${fg}">${v.toFixed(0)}</span>`;
}

function renderAll() {
  syncPickerSelection();
  updatePickerButton();
  renderTableHeaders();
  renderCatPills();
  const pool = getPoolRuns();
  const multiKeys = getMultiEffortKeys(pool);
  const runs = getActiveRuns();
  const cats = DATA.categories || [];
  const catObj = cats.find(c => c.id === activeCat);
  const catLabel = catObj ? catObj.label : 'Overall';

  document.getElementById('suiteBadge').textContent = DATA.suite_label || activeSuite;
  document.getElementById('heroSub').textContent = DATA.subtitle || '';

  const fullRuns = runs.filter(r => r.is_full);
  const topScore = fullRuns.length ? fullRuns.slice().sort((a,b) => b.overall_score - a.overall_score)[0] : runs[0];
  const bestVal = fullRuns.length ? fullRuns.slice().sort((a,b) => (b.overall_score / Math.max(0.005, b.cost_per_100_turns_usd)) - (a.overall_score / Math.max(0.005, a.cost_per_100_turns_usd)))[0] : null;
  document.getElementById('heroStats').innerHTML = `
    <div class="stat-chip"><div class="k">Models</div><div class="v">${runs.length}${runs.length !== pool.length ? ` / ${pool.length}` : ''}</div></div>
    <div class="stat-chip"><div class="k">Top Score</div><div class="v">${topScore ? esc(runLabel(topScore, multiKeys)) : '—'}</div></div>
    <div class="stat-chip"><div class="k">Best Value</div><div class="v">${bestVal ? esc(runLabel(bestVal, multiKeys)) : '—'}</div></div>
    <div class="stat-chip"><div class="k">A/B Votes</div><div class="v">${DATA.vote_count}</div></div>
  `;

  const labSel = document.getElementById('fLab');
  const prevLab = labSel.value;
  const labs = [...new Set(runs.map(r => r.lab))].sort();
  labSel.innerHTML = '<option value="">All labs</option>' + labs.map(l => `<option value="${esc(l)}">${esc(l)}</option>`).join('');
  labSel.value = prevLab;

  document.getElementById('scoreCardTitle').textContent = activeCat === 'overall' ? 'Discord Score' : `${catLabel} Score`;
  document.getElementById('wideChartTitle').textContent = activeCat === 'overall' ? 'Overall Discord Score' : `${catLabel} Category Score`;

  const scoreItems = runs
    .map(r => ({ r, val: scoreFor(r, activeCat) }))
    .filter(x => x.val != null)
    .sort((a, b) => b.val - a.val)
    .map(({ r, val }) => {
      const lbl = runLabel(r, multiKeys);
      return {
        label: lbl, shortLabel: lbl, lab: r.lab, color: r.color,
        val, fmt: val.toFixed(0), fileName: r.file_name,
      };
    });
  renderBarChart('chartScore', scoreItems, { maxVal: 100, plotH: 215, barW: 40, gap: 11 });
  renderBarChart('chartWide', scoreItems, { maxVal: 100, plotH: 210, barW: 42, gap: 11 });

  const costItems = runs.slice()
    .sort((a, b) => a.cost_per_100_turns_usd - b.cost_per_100_turns_usd)
    .map(r => {
      const lbl = runLabel(r, multiKeys);
      return {
        label: lbl, shortLabel: lbl, lab: r.lab, color: r.color,
        val: r.cost_per_100_turns_usd, fmt: '$' + r.cost_per_100_turns_usd.toFixed(3),
        breakdown: (r.telemetry || {}).cost_breakdown || null,
        fileName: r.file_name,
      };
    });
  renderCostChart('chartCost', costItems);

  renderScatter(runs, multiKeys);

  const timeItems = runs.slice()
    .sort((a, b) => a.avg_latency_ms - b.avg_latency_ms)
    .map(r => {
      const lbl = runLabel(r, multiKeys);
      return {
        label: lbl, shortLabel: lbl, lab: r.lab, color: r.color,
        val: r.avg_latency_ms / 1000, fmt: (r.avg_latency_ms / 1000).toFixed(1) + 's', fileName: r.file_name,
      };
    });
  renderBarChart('chartTime', timeItems, { plotH: 180, barW: 46, gap: 10 });

  renderTable();

  document.getElementById('heatmapBody').innerHTML = runs.slice()
    .sort((a, b) => b.overall_score - a.overall_score)
    .map(r => {
      const c = r.category_scores || {};
      const gateTd = activeSuite === 'v2' ? `<td class="num">${hmCell(r.gate_pass_rate)}</td>` : '';
      const catTds = cats.map(cat => `<td class="num">${hmCell(c[cat.id])}</td>`).join('');
      return `<tr onclick="openModelDetail('${esc(r.file_name)}')">
        <td><span class="lab-dot" style="background:${r.color}"></span><b>${esc(runLabel(r, multiKeys))}</b></td>
        <td class="num">${hmCell(r.overall_score)}</td>
        ${gateTd}
        ${catTds}
      </tr>`;
    }).join('');
}

function openInspector(fileName, catFilter, statusFilter) {
  const sel = document.getElementById('inspModel');
  sel.value = fileName;
  if (catFilter !== undefined) document.getElementById('inspCat').value = catFilter;
  if (statusFilter !== undefined) document.getElementById('inspStatus').value = statusFilter;
  setTab('inspector');
  renderInspector();
}

function openModelDetail(fileName, keepCompare) {
  const run = DATA.runs.find(r => r.file_name === fileName);
  if (!run) return;
  activeModelFile = fileName;
  if (!keepCompare || compareModelFile === fileName) compareModelFile = '';
  setTab('model', true);
  const multiKeys = getMultiEffortKeys(getPoolRuns());
  const eff = (run.reasoning_effort || 'none').toLowerCase();
  const slug = (multiKeys.has(run.model_key) && eff !== 'none' && eff !== 'auto')
    ? `${run.model_key}@${eff}`
    : run.model_key;
  window.location.hash = 'model/' + encodeURIComponent(slug);
  renderModelDetail();
  window.scrollTo({ top: 0, behavior: 'instant' });
}

function _resolveModelHash(rawSlug) {
  const pool = getPoolRuns();
  if (rawSlug.includes('@')) {
    const [mk, eff] = rawSlug.split('@');
    return pool.find(r => r.model_key === mk && (r.reasoning_effort || 'none').toLowerCase() === eff.toLowerCase())
      || DATA.runs.find(r => r.model_key === mk && (r.reasoning_effort || 'none').toLowerCase() === eff.toLowerCase());
  }
  return pool.find(r => r.model_key === rawSlug) || DATA.runs.find(r => r.model_key === rawSlug);
}

function setCompareModel(fileName) {
  compareModelFile = fileName || '';
  renderModelDetail();
}

function jumpToArena(fileA, fileB) {
  const selA = document.getElementById('arenaA');
  const selB = document.getElementById('arenaB');
  if (fileA) selA.value = fileA;
  if (fileB && fileB !== fileA) {
    selB.value = fileB;
  } else {
    const other = getActiveRuns().find(r => r.file_name !== fileA);
    if (other) selB.value = other.file_name;
  }
  setTab('arena');
  startArena();
}

function _median(nums) {
  const arr = nums.filter(x => x != null && !isNaN(x)).slice().sort((a, b) => a - b);
  if (!arr.length) return null;
  const m = Math.floor(arr.length / 2);
  return arr.length % 2 ? arr[m] : (arr[m - 1] + arr[m]) / 2;
}

function _rankIn(cohort, run, getter, lowerBetter) {
  const valid = cohort.filter(r => getter(r) != null && !isNaN(getter(r)));
  if (!valid.length) return { rank: null, total: 0, pct: 0.5 };
  const sorted = valid.slice().sort((a, b) => lowerBetter ? (getter(a) - getter(b)) : (getter(b) - getter(a)));
  const idx = sorted.findIndex(r => r.file_name === run.file_name);
  if (idx === -1) return { rank: null, total: sorted.length, pct: 0.5 };
  const rank = idx + 1;
  const pct = sorted.length === 1 ? 0 : idx / (sorted.length - 1);
  return { rank, total: sorted.length, pct };
}

function _fmtCompactTok(n) {
  if (n == null || isNaN(n)) return '—';
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(n >= 10_000_000 ? 1 : 2).replace(/\.0+$/, '') + 'M';
  if (n >= 10_000) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
  if (n >= 1000) return (n / 1000).toFixed(2).replace(/0+$/, '').replace(/\.$/, '') + 'k';
  return String(Math.round(n));
}

function _fmtPriceM(v) {
  if (v == null || isNaN(v)) return '—';
  if (v === 0) return '$0.00';
  if (v < 0.1) return '$' + v.toFixed(3);
  return '$' + v.toFixed(2);
}

function _fmtRunDate(ts) {
  if (!ts || ts.length < 8) return ts || '';
  return `${ts.slice(0,4)}-${ts.slice(4,6)}-${ts.slice(6,8)}`;
}

function _kpiIconSvg(kind, color) {
  const stroke = color;
  if (kind === 'cap') {
    return `<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="${stroke}" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M22 10 12 5 2 10l10 5 10-5z"/><path d="M6 12v5c0 1.6 2.7 3 6 3s6-1.4 6-3v-5"/></svg>`;
  }
  if (kind === 'hourglass') {
    return `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="${stroke}" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M5 22h14"/><path d="M5 2h14"/><path d="M17 22v-4.2a2 2 0 0 0-.6-1.4L12 12l-4.4 4.4a2 2 0 0 0-.6 1.4V22"/><path d="M7 2v4.2a2 2 0 0 0 .6 1.4L12 12l4.4-4.4a2 2 0 0 0 .6-1.4V2"/></svg>`;
  }
  if (kind === 'dollar') {
    return `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="${stroke}" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M14.8 9A2.5 2.5 0 0 0 12 7c-1.5 0-2.5.8-2.5 2s1 1.8 2.5 2.2 2.5 1 2.5 2.3-1 2.5-2.5 2.5a2.5 2.5 0 0 1-2.8-2"/><path d="M12 5.5v13"/></svg>`;
  }
  return `<svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="${stroke}" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8v.5z"/></svg>`;
}

function _tierFromPct(pct, higherIconIsBetter) {
  const cls = pct <= 0.35 ? 'good' : pct <= 0.70 ? 'mid' : 'bad';
  const color = cls === 'good' ? '#4ade80' : cls === 'mid' ? '#fbbf24' : '#f87171';
  let count;
  if (higherIconIsBetter) {
    count = pct <= 0.20 ? 4 : pct <= 0.48 ? 3 : pct <= 0.75 ? 2 : 1;
  } else {
    count = pct <= 0.25 ? 1 : pct <= 0.52 ? 2 : pct <= 0.78 ? 3 : 4;
  }
  return { cls, color, count };
}

function _formatProviderLabel(meta) {
  const p = (meta.provider || '').toLowerCase();
  const t = (meta.access_tier || '').toLowerCase();
  const provMap = {
    pollinations: 'Pollinations',
    vertex: 'Vertex AI',
    vertex_meta: 'Vertex AI (Meta)',
    groq: 'Groq',
    google: 'Google AI Studio',
  };
  const pName = provMap[p] || (meta.provider ? meta.provider : '—');
  if (t && t !== p && p === 'pollinations') return `${pName} · ${t.charAt(0).toUpperCase() + t.slice(1)}`;
  return pName;
}

function renderModelDetail() {
  const root = document.getElementById('modelDetailRoot');
  const run = DATA.runs.find(r => r.file_name === activeModelFile);
  if (!run) {
    root.innerHTML = '<div class="card" style="color:var(--dim)">Model run not found in this suite.</div>';
    return;
  }
  const pool = getPoolRuns();
  const multiKeys = getMultiEffortKeys(pool);
  const activeRuns = getActiveRuns();
  const cohort = activeRuns.some(r => r.file_name === run.file_name) ? activeRuns : [...activeRuns, run];
  const cmp = compareModelFile ? DATA.runs.find(r => r.file_name === compareModelFile) : null;
  const cats = DATA.categories || [];
  const tel = run.telemetry || {};
  const meta = run.catalog_meta || {};
  const hs = DATA.human_stats[run.model_key];
  const effLower = (run.reasoning_effort || 'none').toLowerCase();
  const siblingEfforts = pool
    .filter(r => r.model_key === run.model_key)
    .sort((a, b) => b.overall_score - a.overall_score);
  const baseTitle = run.display_name || run.model_key;
  const titleName = (siblingEfforts.length > 1 && effLower !== 'none' && effLower !== 'auto')
    ? `${baseTitle} (${effortTitle(effLower)})`
    : baseTitle;

  const rScore = _rankIn(cohort, run, r => r.overall_score, false);
  const rSpeed = _rankIn(cohort, run, r => r.avg_latency_ms, true);
  const rCost = _rankIn(cohort, run, r => r.cost_per_100_turns_usd, true);
  const rVerb = _rankIn(cohort, run, r => (r.telemetry || {}).avg_completion_tokens, true);

  const tScore = _tierFromPct(rScore.pct, true);
  const tSpeed = _tierFromPct(rSpeed.pct, false);
  const tCost = _tierFromPct(rCost.pct, false);
  const tVerb = _tierFromPct(rVerb.pct, false);

  const medScore = _median(cohort.map(r => r.overall_score));
  const medSec = _median(cohort.map(r => r.avg_latency_ms / 1000));
  const medCost = _median(cohort.map(r => r.cost_per_100_turns_usd));
  const medTok = _median(cohort.map(r => (r.telemetry || {}).avg_completion_tokens));
  const medVis = _median(cohort.map(r => (r.telemetry || {}).avg_visible_chars));

  let dScoreHtml = '', dSpeedHtml = '', dCostHtml = '', dVerbHtml = '';
  if (cmp) {
    const cTel = cmp.telemetry || {};
    const cName = esc(runLabel(cmp, multiKeys));
    const ds = run.overall_score - cmp.overall_score;
    dScoreHtml = `<div class="kpi-delta"><span>vs ${cName} (${cmp.overall_score.toFixed(1)})</span><span class="${ds > 0.05 ? 'delta-pos' : ds < -0.05 ? 'delta-neg' : 'delta-flat'}">${ds >= 0 ? '+' : ''}${ds.toFixed(1)} pts</span></div>`;

    const myS = run.avg_latency_ms / 1000, cmpS = cmp.avg_latency_ms / 1000;
    const speedRatio = myS > 0 && cmpS > 0 ? (cmpS / myS) : 1;
    const speedStr = Math.abs(myS - cmpS) < 0.05 ? 'Same speed' : (myS < cmpS ? `${speedRatio.toFixed(1)}× faster` : `${(1 / speedRatio).toFixed(1)}× slower`);
    dSpeedHtml = `<div class="kpi-delta"><span>vs ${cName} (${cmpS.toFixed(1)}s)</span><span class="${myS < cmpS - 0.05 ? 'delta-pos' : myS > cmpS + 0.05 ? 'delta-neg' : 'delta-flat'}">${speedStr}</span></div>`;

    const myC = run.cost_per_100_turns_usd, cmpC = cmp.cost_per_100_turns_usd;
    const costStr = Math.abs(myC - cmpC) < 0.0005 ? 'Same cost' : (myC < cmpC ? `${(cmpC / Math.max(1e-6, myC)).toFixed(1)}× cheaper` : `${(myC / Math.max(1e-6, cmpC)).toFixed(1)}× pricier`);
    dCostHtml = `<div class="kpi-delta"><span>vs ${cName} ($${cmpC.toFixed(3)})</span><span class="${myC < cmpC - 0.0005 ? 'delta-pos' : myC > cmpC + 0.0005 ? 'delta-neg' : 'delta-flat'}">${costStr}</span></div>`;

    const myT = tel.avg_completion_tokens || 0, cmpT = cTel.avg_completion_tokens || 0;
    const tokDiff = myT - cmpT;
    const tokStr = Math.abs(tokDiff) < 5 ? 'Similar' : (myT < cmpT ? `${(cmpT / Math.max(1, myT)).toFixed(1)}× shorter` : `${(myT / Math.max(1, cmpT)).toFixed(1)}× longer`);
    dVerbHtml = `<div class="kpi-delta"><span>vs ${cName} (${_fmtCompactTok(cmpT)} tok)</span><span class="${myT < cmpT - 5 ? 'delta-pos' : myT > cmpT + 5 ? 'delta-neg' : 'delta-flat'}">${tokStr}</span></div>`;
  }

  const costSubs = [];
  if (meta.in_per_m != null) costSubs.push(`<span>In <b>${_fmtPriceM(meta.in_per_m)}</b>/1M</span>`);
  if (meta.out_per_m != null) costSubs.push(`<span>Out <b>${_fmtPriceM(meta.out_per_m)}</b>/1M</span>`);
  if (meta.cache_discount_pct != null) costSubs.push(`<span>Cache disc <b>${meta.cache_discount_pct}%</b></span>`);
  if (!costSubs.length) costSubs.push(`<span>Total run <b>$${Number(run.total_cost_usd || 0).toFixed(4)}</b></span>`);

  const intelSubs = [];
  if (run.gate_pass_rate != null) intelSubs.push(`<span>Gate pass <b>${run.gate_pass_rate.toFixed(1)}%</b></span>`);
  if (hs && hs.win_rate != null) intelSubs.push(`<span>A/B win <b>${hs.win_rate}%</b> (${hs.total})</span>`);
  intelSubs.push(`<span>Errors <b>${run.fallbacks_or_errors || 0}</b></span>`);

  const perfSubs = [];
  if (tel.est_tok_per_sec != null) perfSubs.push(`<span>Output <b>~${tel.est_tok_per_sec} tok/s</b></span>`);
  if (tel.avg_steps != null) perfSubs.push(`<span>Avg <b>${tel.avg_steps}</b> steps/task</span>`);

  const verbSubs = [
    `<span>Visible <b>${tel.avg_visible_chars ?? '—'}</b> chars/task</span>`,
    `<span>Reas <b>${Number(run.reasoning_pct || 0).toFixed(1)}%</b></span>`,
    `<span>In <b>${_fmtCompactTok(tel.avg_prompt_tokens)}</b> tok/task</span>`,
  ];

  const mySec = run.avg_latency_ms / 1000;
  const myCost = run.cost_per_100_turns_usd;
  const myTok = tel.avg_completion_tokens || 0;
  const myVis = tel.avg_visible_chars || 0;

  const scorePhrase = rScore.pct <= 0.25 ? 'ranks in the top quartile of' : rScore.pct <= 0.55 ? 'ranks above the median in' : rScore.pct <= 0.80 ? 'ranks below the median in' : 'ranks in the bottom quartile of';
  const costPhrase = rCost.pct <= 0.30 ? 'low-cost' : rCost.pct <= 0.65 ? 'mid-priced' : 'high-cost';
  const speedPhrase = rSpeed.pct <= 0.30 ? 'fast' : rSpeed.pct <= 0.65 ? 'average speed' : 'slow';
  const verbPhrase = rVerb.pct <= 0.30 ? 'concise' : rVerb.pct <= 0.65 ? 'moderate output length' : 'verbose';

  const catList = cats
    .map(c => ({ id: c.id, label: c.label, val: (run.category_scores || {})[c.id] }))
    .filter(c => c.val != null);
  const sortedCats = catList.slice().sort((a, b) => b.val - a.val);
  const bestCats = sortedCats.filter(c => c.val === sortedCats[0]?.val).slice(0, 2);
  const worstCat = sortedCats[sortedCats.length - 1];
  const catSummarySentence = sortedCats.length >= 2
    ? `Strongest in <b>${bestCats.map(c => esc(c.label)).join(' & ')}</b> (${bestCats[0].val.toFixed(0)}); weakest in <b>${esc(worstCat.label)}</b> (${worstCat.val.toFixed(0)}).`
    : '';

  const gateClause = run.gate_pass_rate != null ? ` with <b>${run.gate_pass_rate.toFixed(1)}%</b> hard-gate pass` : '';
  const priceDetail = meta.in_per_m != null && meta.out_per_m != null
    ? `Catalog rates: <b>${_fmtPriceM(meta.in_per_m)}</b>/1M in, <b>${_fmtPriceM(meta.out_per_m)}</b>/1M out${meta.cache_discount_pct != null ? ` (${meta.cache_discount_pct}% cache discount)` : ''}. `
    : '';
  const cacheClause = tel.cache_hit_pct != null ? ` (${tel.cache_hit_pct}% cache hits)` : '';
  const reasNote = (run.reasoning_pct || 0) >= 45
    ? `, with ${run.reasoning_pct.toFixed(1)}% thinking tokens and <b>${myVis}</b> visible chars/task`
    : `, averaging <b>${myVis}</b> visible chars/task (median: ${medVis != null ? Math.round(medVis) : '—'})`;

  const paragraphs = [
    `<b>${esc(titleName)}</b> ${scorePhrase} DiscordBench ${esc(DATA.suite_label)} (#${rScore.rank ?? '—'}/${rScore.total}) — ${costPhrase}, ${speedPhrase}, ${verbPhrase}. ${catSummarySentence}`,
    `Scores <b>${run.overall_score.toFixed(1)}</b>${gateClause} against a cohort median of <b>${medScore != null ? medScore.toFixed(1) : '—'}</b>. Across ${run.task_count} tasks it produced <b>${_fmtCompactTok(myTok)}</b> output tokens/task (median: <b>${_fmtCompactTok(medTok)}</b>)${reasNote}.`,
    `${priceDetail}Realized cost is <b>$${myCost.toFixed(3)}</b>/100 turns${cacheClause} vs. <b>$${medCost != null ? medCost.toFixed(3) : '—'}</b> median. Mean latency is <b>${mySec.toFixed(1)}s</b>/task vs. <b>${medSec != null ? medSec.toFixed(1) : '—'}s</b> median${tel.avg_steps != null ? ` across <b>${tel.avg_steps}</b> calls/task` : ''}.`,
  ];

  const catBarsHtml = cats.map(c => {
    const val = (run.category_scores || {})[c.id];
    const cmpVal = cmp ? (cmp.category_scores || {})[c.id] : null;
    const medVal = _median(cohort.map(r => (r.category_scores || {})[c.id]));
    const pct = val != null ? Math.max(0, Math.min(100, val)) : 0;
    const fillCol = pct >= 85 ? '#4ade80' : pct >= 65 ? '#a3e635' : pct >= 45 ? '#fbbf24' : '#f87171';
    const medMark = medVal != null ? `<div class="cat-bar-med" style="left:${Math.max(0, Math.min(100, medVal))}%" title="Cohort median: ${medVal.toFixed(0)}"></div>` : '';
    const cmpBar = cmpVal != null ? `<div class="cat-bar-cmp" style="width:${Math.max(0, Math.min(100, cmpVal))}%;background:${cmp.color}" title="${esc(cmp.model_key)}: ${cmpVal.toFixed(0)}"></div>` : '';
    const extraPad = cmpVal != null ? 'padding-bottom:13px;' : '';
    return `<div class="cat-bar-row" style="${extraPad}" onclick="openInspector('${esc(run.file_name)}', '${esc(c.id)}', 'all')" title="Inspect ${esc(c.label)} tasks">
      <div style="font-size:12.5px;color:var(--text);font-weight:500;">${esc(c.label)}</div>
      <div class="cat-bar-track">
        <div class="cat-bar-fill" style="width:${pct}%;background:${fillCol}"></div>
        ${medMark}
        ${cmpBar}
      </div>
      <div style="text-align:right;font-size:13px;font-weight:600;font-variant-numeric:tabular-nums;color:${fillCol}">${val != null ? val.toFixed(0) : '—'}</div>
    </div>`;
  }).join('');

  const missedTasks = (run.tasks || []).filter(t => t.gate_passed === false || Number(t.score || 0) < 0.8);
  const missedHtml = missedTasks.length
    ? `<div class="card section-gap">
        <div class="card-title" style="margin-bottom:10px;">Missed &amp; Gate-Failed Tasks (${missedTasks.length}/${run.task_count})</div>
        <div style="display:flex;flex-wrap:wrap;gap:8px;">
          ${missedTasks.map(t => {
            const failedGates = (t.det_checks || []).filter(c => c.gate && !c.passed).map(c => c.name);
            const tag = t.gate_passed === false
              ? `<span class="badge gate-pill">GATE${failedGates.length ? ': ' + esc(failedGates[0]) : ''}</span>`
              : `<span class="badge ${t.score >= 0.5 ? 'part' : 'fail'}">${(t.score * 100).toFixed(0)}</span>`;
            return `<button class="miss-chip" onclick="openInspector('${esc(run.file_name)}', '${esc(t.category)}', '${t.gate_passed === false ? 'gate_fail' : 'miss'}')"><span>${esc(t.task_id)}</span>${tag}</button>`;
          }).join('')}
        </div>
      </div>`
    : `<div class="card section-gap" style="border-color:#164e2b;background:#091a10;">
        <div class="card-title" style="color:#4ade80;margin:0;">All ${run.task_count}/${run.task_count} tasks passed</div>
      </div>`;

  const textGlyph = `<span class="mod-on" title="Text" style="font-family:var(--serif);font-weight:700;font-size:14px;">T</span>`;
  const imgGlyph = `<svg class="${meta.vision ? 'mod-on' : 'mod-off'}" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><title>${meta.vision ? 'Image input supported' : 'No image input'}</title><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/></svg>`;

  const specRows = [
    ['Model ID', `<code style="font-family:var(--mono);font-size:12px;color:#d1d5db;">${esc(run.model_id || run.model_key)}</code>`],
    ['Tested effort', esc(run.reasoning_effort || 'none')],
    ['Provider', esc(_formatProviderLabel(meta))],
  ];
  if (meta.vision !== undefined) {
    specRows.push(['Input modality', `<span class="mod-icons">${textGlyph}${imgGlyph}</span>`]);
    specRows.push(['Output modality', `<span class="mod-icons">${textGlyph}</span>`]);
  }
  if (meta.context_length) {
    specRows.push(['Context window', _fmtCompactTok(meta.context_length)]);
  }
  if (meta.tools !== undefined) {
    specRows.push(['Tool calling', meta.tools ? '<span style="color:#4ade80">Supported</span>' : '<span style="color:var(--dim)">No</span>']);
  }
  if (meta.response_format !== undefined) {
    specRows.push(['Structured JSON', meta.response_format ? '<span style="color:#4ade80">Supported</span>' : '<span style="color:var(--dim)">No</span>']);
  }
  if (meta.in_per_m != null && meta.out_per_m != null) {
    specRows.push(['Token pricing (In / Out)', `${_fmtPriceM(meta.in_per_m)} / ${_fmtPriceM(meta.out_per_m)} per 1M`]);
  }
  if (meta.cached_per_m != null) {
    specRows.push(['Cached input price', `${_fmtPriceM(meta.cached_per_m)} per 1M${meta.cache_discount_pct != null ? ` (${meta.cache_discount_pct}% off)` : ''}`]);
  }
  if (tel.cache_hit_pct != null) {
    specRows.push(['Observed cache hit', `${tel.cache_hit_pct}% (${_fmtCompactTok(tel.total_cached_tokens)} / ${_fmtCompactTok(tel.total_prompt_tokens)})`]);
  }
  if (hs && hs.win_rate != null) {
    specRows.push(['Blind A/B Win Rate', `${hs.win_rate}% (${hs.wins}W-${hs.losses}L-${hs.ties}T)`]);
  }

  const cmpOpts = '<option value="">Compare vs model...</option>' + pool
    .filter(r => r.file_name !== run.file_name)
    .sort((a, b) => b.overall_score - a.overall_score)
    .map(r => `<option value="${esc(r.file_name)}" ${r.file_name === compareModelFile ? 'selected' : ''}>${esc(runLabel(r, multiKeys))} (${r.overall_score.toFixed(1)})</option>`)
    .join('');

  const selfBadge = run.self_judged ? `<span class="badge self-judge">self-judged</span>` : '';
  const partBadge = run.is_full ? '' : `<span class="badge partial-run">${run.task_count}t partial</span>`;
  const provChip = meta.provider ? `<span class="md-sep">·</span><span>${esc(_formatProviderLabel(meta))}</span>` : '';
  const effSwitcher = siblingEfforts.length > 1
    ? `<span class="eff-switch">${siblingEfforts.map(sr => {
        const se = effortTitle(sr.reasoning_effort || 'none');
        return `<button type="button" class="eff-pill ${sr.file_name === run.file_name ? 'active' : ''}" onclick="openModelDetail('${esc(sr.file_name)}', true)">${esc(se)} (${sr.overall_score.toFixed(1)})</button>`;
      }).join('')}</span>`
    : '';

  root.innerHTML = `
    <div class="md-breadcrumb">
      <span class="md-back" onclick="setTab('overview')">← All Models</span>
      <span class="md-sep">·</span>
      <span><span class="lab-dot" style="background:${run.color};margin-right:5px;"></span>${esc(run.lab)}</span>
      ${provChip}
      <span class="md-sep">·</span>
      <span>Suite ${esc(DATA.suite_label)}</span>
      <span class="md-sep">·</span>
      <span>Effort ${esc(effLower)}</span>
      <span class="md-sep">·</span>
      <span>Run ${_fmtRunDate(run.run_ts)}</span>
      ${partBadge}${selfBadge}
    </div>

    <div class="md-header">
      <h1 class="md-title">${esc(titleName)}</h1>
      <div class="md-actions">
        ${effSwitcher}
        <select onchange="setCompareModel(this.value)" style="min-width:190px;">${cmpOpts}</select>
        <button class="btn-ghost" onclick="jumpToArena('${esc(run.file_name)}', '${esc(compareModelFile)}')">Blind A/B Arena</button>
        <button class="btn-primary" onclick="openInspector('${esc(run.file_name)}', '', 'all')">Inspect Tasks</button>
      </div>
    </div>

    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-pill">Intelligence</span>
          <span class="kpi-rank"><b>#${rScore.rank ?? '—'}</b> / ${rScore.total}</span>
        </div>
        <div class="kpi-icons">${Array.from({length: tScore.count}, () => _kpiIconSvg('cap', tScore.color)).join('')}</div>
        <div>
          <div class="kpi-subs">${intelSubs.join('')}</div>
          <div class="kpi-main">
            <span class="kpi-val ${tScore.cls}">${run.overall_score.toFixed(1)}</span>
            <span class="kpi-label">DiscordBench ${esc(DATA.suite_label)}<br>Score</span>
          </div>
          ${dScoreHtml}
        </div>
      </div>

      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-pill">Performance</span>
          <span class="kpi-rank"><b>#${rSpeed.rank ?? '—'}</b> / ${rSpeed.total}</span>
        </div>
        <div class="kpi-icons">${Array.from({length: tSpeed.count}, () => _kpiIconSvg('hourglass', tSpeed.color)).join('')}</div>
        <div>
          <div class="kpi-subs">${perfSubs.join('')}</div>
          <div class="kpi-main">
            <span class="kpi-val ${tSpeed.cls}">${mySec.toFixed(1)}s</span>
            <span class="kpi-label">Avg wall-clock<br>time per task</span>
          </div>
          ${dSpeedHtml}
        </div>
      </div>

      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-pill">Cost</span>
          <span class="kpi-rank"><b>#${rCost.rank ?? '—'}</b> / ${rCost.total}</span>
        </div>
        <div class="kpi-icons">${Array.from({length: tCost.count}, () => _kpiIconSvg('dollar', tCost.color)).join('')}</div>
        <div>
          <div class="kpi-subs">${costSubs.join('')}</div>
          <div class="kpi-main">
            <span class="kpi-val ${tCost.cls}">$${myCost.toFixed(3)}</span>
            <span class="kpi-label">Cost per 100<br>Discord turns</span>
          </div>
          ${dCostHtml}
        </div>
      </div>

      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-pill">Verbosity</span>
          <span class="kpi-rank"><b>#${rVerb.rank ?? '—'}</b> / ${rVerb.total}</span>
        </div>
        <div class="kpi-icons">${Array.from({length: tVerb.count}, () => _kpiIconSvg('bubble', tVerb.color)).join('')}</div>
        <div>
          <div class="kpi-subs">${verbSubs.join('')}</div>
          <div class="kpi-main">
            <span class="kpi-val ${tVerb.cls}">${_fmtCompactTok(myTok)}</span>
            <span class="kpi-label">Avg output tokens<br>per task</span>
          </div>
          ${dVerbHtml}
        </div>
      </div>
    </div>

    <div class="md-body">
      <div>
        <div class="md-prose">${paragraphs.map(p => `<p>${p}</p>`).join('')}</div>
        <div class="card">
          <div class="card-title">Category Breakdown${cmp ? ` <span style="font-size:12px;color:var(--muted);font-weight:400;">· thin bar = <b style="color:${cmp.color}">${esc(runLabel(cmp, multiKeys))}</b></span>` : ''}</div>
          <div class="card-sub">Vertical tick = cohort median</div>
          ${catBarsHtml}
        </div>
        ${missedHtml}
      </div>

      <div class="card">
        <div class="card-title" style="margin-bottom:8px;">Capabilities &amp; Pricing</div>
        <table class="spec-table">
          <tbody>
            ${specRows.map(([k, v]) => `<tr><td class="sk">${k}</td><td class="sv">${v}</td></tr>`).join('')}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

function renderTaskBody(t, showPrompt) {
  if (t.turns && t.turns.length > 1) {
    return t.turns.map(turn => {
      const tools = (turn.tool_calls || []).map(tc => `${tc.name}(${JSON.stringify(tc.args)}) -> ${String(tc.output_preview||'').slice(0,160)}`).join('\n');
      const filesTag = (turn.files && turn.files.length) ? `<div style="font-size:11px;color:#93c5fd;margin-bottom:6px;">Attachments: ${esc(turn.files.join(', '))}</div>` : '';
      return `<div class="turn-block">
        <div class="turn-label">Turn ${turn.turn} · ${(turn.latency_ms/1000).toFixed(1)}s</div>
        ${showPrompt ? `<div class="task-prompt">${esc(turn.user)}</div>` : ''}
        ${tools ? `<div class="tool-pre">${esc(tools)}</div>` : ''}
        ${filesTag}
        ${renderUiPreviewHtml(turn.ui_preview)}
        <div class="task-resp">${esc(turn.raw_response || '(no text)')}</div>
      </div>`;
    }).join('');
  }
  const tools = (t.tool_calls || []).map(tc => `${tc.name}(${JSON.stringify(tc.args)}) -> ${String(tc.output_preview||'').slice(0,160)}`).join('\n');
  const filesTag = (t.files && t.files.length) ? `<div style="font-size:11px;color:#93c5fd;margin-bottom:6px;">Attachments: ${esc(t.files.join(', '))}</div>` : '';
  const imgTag = (showPrompt && t.image_asset)
    ? `<div style="margin:6px 0 10px;"><a href="/assets/${encodeURIComponent(t.image_asset)}" target="_blank" rel="noopener"><img src="/assets/${encodeURIComponent(t.image_asset)}" alt="${esc(t.image_asset)}" style="max-width:420px;max-height:280px;border-radius:8px;border:1px solid var(--border);display:block;"></a></div>`
    : '';
  return `
    ${showPrompt ? `<div class="task-prompt">${esc(t.prompt)}</div>` : ''}
    ${imgTag}
    ${tools ? `<div class="tool-pre">${esc(tools)}</div>` : ''}
    ${filesTag}
    ${renderUiPreviewHtml(t.ui_preview)}
    <div class="task-resp">${esc(t.raw_response || '(no text)')}</div>
  `;
}

function renderInspector() {
  const fn = document.getElementById('inspModel').value;
  const cat = document.getElementById('inspCat').value;
  const st = document.getElementById('inspStatus').value;
  const run = DATA.runs.find(r => r.file_name === fn);
  const el = document.getElementById('inspList');
  if (!run) { el.innerHTML = '<div style="color:var(--dim);padding:20px;">No runs recorded for this suite yet.</div>'; return; }

  const tasks = (run.tasks || []).filter(t => {
    if (cat && t.category !== cat) return false;
    if (st === 'gate_fail' && t.gate_passed !== false) return false;
    if (st === 'miss' && t.score >= 0.8) return false;
    if (st === 'pass' && t.score < 0.8) return false;
    return true;
  });

  el.innerHTML = tasks.map(t => {
    const cls = t.score >= 0.8 ? 'ok' : t.score >= 0.5 ? 'part' : 'fail';
    const gateFailBadge = t.gate_passed === false ? `<span class="badge gate-pill">GATE FAIL</span>` : '';
    const mtBadge = (t.turns && t.turns.length > 1) ? `<span class="badge">${t.turns.length} turns</span>` : '';
    const dets = (t.det_checks || []).map(c => {
      const gPrefix = c.gate ? 'GATE:' : '';
      return `<span class="badge ${c.passed?'ok':'fail'}" title="${esc(c.detail)}">${c.passed?'✓':'✗'} ${gPrefix}${esc(c.name)}</span>`;
    }).join('');
    const rubs = (t.rubric_verdicts || []).map(v => {
      const sc = v.score != null ? Number(v.score) : (v.passed ? 1 : 0);
      const cls = sc >= 1 ? 'ok' : sc > 0 ? 'part' : 'fail';
      const icon = sc >= 1 ? '✓' : sc > 0 ? '½' : '✗';
      return `<span class="badge ${cls}" title="${esc(v.criterion)}">${icon} ${esc(v.note||v.criterion)}</span>`;
    }).join('');
    return `<div class="task-card">
      <div class="task-head">
        <div><b>${esc(t.task_id)}</b> <span style="color:var(--muted)">— ${esc(t.title)}</span> <span class="badge">${esc(t.category)}</span> ${mtBadge} ${gateFailBadge}</div>
        <div style="display:flex;gap:8px;align-items:center;">
          <span style="font-size:12px;color:var(--muted)">${(t.latency_ms/1000).toFixed(1)}s · $${t.cost_usd.toFixed(5)} · ${t.completion_tokens} tok</span>
          <span class="badge ${cls}">${(t.score*100).toFixed(0)}</span>
        </div>
      </div>
      ${renderTaskBody(t, true)}
      <div class="checks-row">${dets}${rubs}</div>
    </div>`;
  }).join('') || '<div style="color:var(--dim);padding:20px;">No tasks match this filter.</div>';
}

/* Blind A/B Arena */
function startArena() {
  const a = DATA.runs.find(r => r.file_name === document.getElementById('arenaA').value);
  const b = DATA.runs.find(r => r.file_name === document.getElementById('arenaB').value);
  if (!a || !b || a === b) return;
  const mapB = Object.fromEntries((b.tasks || []).map(t => [t.task_id, t]));
  arenaDeck = [];
  for (const ta of (a.tasks || [])) {
    const tb = mapB[ta.task_id];
    if (!tb) continue;
    const swap = Math.random() < 0.5;
    arenaDeck.push({
      task_id: ta.task_id, category: ta.category, title: ta.title,
      prompt: ta.prompt, history: ta.history || [],
      isMultiTurn: (ta.turns && ta.turns.length > 1),
      left: swap ? tb : ta, right: swap ? ta : tb,
      leftModel: swap ? b.model_key : a.model_key,
      rightModel: swap ? a.model_key : b.model_key,
    });
  }
  arenaIdx = 0; arenaRevealed = false; arenaVotes = [];
  renderArena();
}

function toggleReveal() { arenaRevealed = !arenaRevealed; renderArena(); }

function renderArenaCard(title, item, modelName) {
  const meta = arenaRevealed
    ? `${esc(modelName)} · ${(item.latency_ms/1000).toFixed(1)}s · $${item.cost_usd.toFixed(5)} · auto ${(item.score*100).toFixed(0)}`
    : `${(item.latency_ms/1000).toFixed(1)}s`;
  const bodyHtml = (item.turns && item.turns.length > 1)
    ? renderTaskBody(item, true)
    : renderTaskBody(item, false);
  return `<div class="card">
    <div style="display:flex;justify-content:space-between;font-size:12px;color:var(--muted);margin-bottom:10px;border-bottom:1px solid var(--border);padding-bottom:8px;">
      <b style="color:var(--text)">${title}</b><span>${meta}</span>
    </div>
    ${bodyHtml}
  </div>`;
}

function renderArena() {
  const prog = document.getElementById('arenaProg');
  const el = document.getElementById('arenaBody');
  if (!arenaDeck.length) { el.innerHTML = '<div class="card" style="color:var(--dim)">No active match.</div>'; return; }
  if (arenaIdx >= arenaDeck.length) {
    prog.textContent = `Complete (${arenaDeck.length}/${arenaDeck.length})`;
    const counts = {};
    for (const v of arenaVotes) counts[v.winner] = (counts[v.winner] || 0) + 1;
    const rows = Object.entries(counts).sort((a,b) => b[1]-a[1])
      .map(([k,n]) => `<tr><td><b>${esc(k)}</b></td><td class="num">${n}</td><td class="num">${((n/arenaVotes.length)*100).toFixed(1)}%</td></tr>`).join('');
    el.innerHTML = `<div class="card"><div class="card-title">Match Results</div><table><thead><tr><th>Winner</th><th class="num">Votes</th><th class="num">Share</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    return;
  }
  const cur = arenaDeck[arenaIdx];
  prog.textContent = `Task ${arenaIdx + 1} / ${arenaDeck.length} · ${cur.category}`;
  const hist = cur.history.length ? `<div class="tool-pre">${cur.history.map(h => esc(h.content)).join('\n')}</div>` : '';
  const promptBox = cur.isMultiTurn
    ? `<div style="font-size:12px;color:var(--muted);">Multi-turn task (${cur.left.turns.length} turns).</div>`
    : `<div style="white-space:pre-wrap;font-size:14px;">${esc(cur.prompt)}</div>`;
  el.innerHTML = `
    <div class="card" style="margin-bottom:14px;">
      <div style="font-size:12px;color:var(--muted);margin-bottom:6px;"><b>${esc(cur.task_id)}</b> — ${esc(cur.title)}</div>
      ${hist}
      ${promptBox}
    </div>
    <div class="arena-grid">
      ${renderArenaCard('Response A', cur.left, cur.leftModel)}
      ${renderArenaCard('Response B', cur.right, cur.rightModel)}
    </div>
    <div class="vote-bar">
      <button class="vote-btn" onclick="castVote('left')">A Wins [A]</button>
      <button class="vote-btn" onclick="castVote('tie')">Tie [S]</button>
      <button class="vote-btn" onclick="castVote('right')">B Wins [D]</button>
      <button class="vote-btn" onclick="castVote('both_bad')">Both Bad [X]</button>
    </div>`;
}

async function castVote(choice) {
  const cur = arenaDeck[arenaIdx];
  const winner = choice === 'left' ? cur.leftModel : (choice === 'right' ? cur.rightModel : choice);
  const rec = { task_id: cur.task_id, left_model: cur.leftModel, right_model: cur.rightModel, choice, winner, ts: new Date().toISOString() };
  arenaVotes.push(rec);
  const res = await fetch(`/api/vote?suite=${activeSuite}`, { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(rec) });
  const upd = await res.json();
  if (upd.human_stats) { DATA.human_stats = upd.human_stats; DATA.vote_count = upd.vote_count; renderAll(); }
  arenaIdx += 1;
  renderArena();
}

document.addEventListener('keydown', e => {
  if (!document.getElementById('view-arena').classList.contains('active')) return;
  if (arenaIdx >= arenaDeck.length) return;
  const k = e.key.toLowerCase();
  if (k === 'a') castVote('left');
  else if (k === 's') castVote('tie');
  else if (k === 'd') castVote('right');
  else if (k === 'x') castVote('both_bad');
});

async function loadData() {
  const res = await fetch(`/api/data?suite=${activeSuite}`);
  DATA = await res.json();

  const opts = DATA.runs.map(r => {
    const eff = (r.reasoning_effort || 'none').toLowerCase();
    const effPart = eff !== 'none' && eff !== 'auto' ? ` · ${eff}` : '';
    const tag = r.is_full ? `${r.overall_score.toFixed(1)}` : `${r.task_count}t partial`;
    return `<option value="${esc(r.file_name)}">${esc(r.model_key)} (${esc(r.run_ts)}${effPart} · ${tag})</option>`;
  }).join('');
  document.getElementById('inspModel').innerHTML = opts;
  document.getElementById('arenaA').innerHTML = opts;
  document.getElementById('arenaB').innerHTML = opts;
  if (DATA.runs.length >= 2) document.getElementById('arenaB').selectedIndex = 1;

  renderAll();
  renderInspector();
  if (DATA.runs.length >= 2 && !arenaDeck.length) startArena();
  else if (DATA.runs.length < 2) renderArena();

  const modelViewActive = document.getElementById('view-model').classList.contains('active');
  if (modelViewActive || window.location.hash.startsWith('#model/')) {
    const hashKey = window.location.hash.startsWith('#model/')
      ? decodeURIComponent(window.location.hash.slice('#model/'.length))
      : null;
    let target = DATA.runs.find(r => r.file_name === activeModelFile);
    if (!target && hashKey) {
      target = _resolveModelHash(hashKey);
    }
    if (target) {
      openModelDetail(target.file_name, true);
    } else if (modelViewActive) {
      setTab('overview');
    }
  }
}

window.addEventListener('hashchange', () => {
  const h = window.location.hash.replace('#', '');
  if (h.startsWith('model/')) {
    const key = decodeURIComponent(h.slice('model/'.length));
    const target = _resolveModelHash(key);
    if (target) {
      activeModelFile = target.file_name;
      setTab('model', true);
      renderModelDetail();
    }
  } else if (['overview', 'categories', 'inspector', 'arena'].includes(h)) {
    setTab(h, true);
  }
});

const hashTab = window.location.hash.replace('#', '');
if (['overview', 'categories', 'inspector', 'arena'].includes(hashTab)) setTab(hashTab, true);
loadData();
</script>
</body>
</html>
"""


class _DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, obj: Any, status: int = 200) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/assets/"):
            rel = parsed.path[len("/assets/") :]
            if "/" in rel or "\\" in rel or ".." in rel or not rel:
                self.send_error(404)
                return
            asset_path = (ASSETS_DIR / rel).resolve()
            if not asset_path.is_file() or asset_path.parent != ASSETS_DIR.resolve():
                self.send_error(404)
                return
            mime = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".webp": "image/webp",
            }.get(asset_path.suffix.lower(), "application/octet-stream")
            raw = asset_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(raw)
            return
        if parsed.path == "/api/data":
            qs = parse_qs(parsed.query)
            suite = "v1" if (qs.get("suite") or ["v2"])[0] == "v1" else "v2"
            cfg = _suite_cfg(suite)
            runs = _load_runs(suite)
            votes = _load_votes(suite)
            self._send_json(
                {
                    "suite": suite,
                    "suite_label": cfg["label"],
                    "subtitle": cfg["subtitle"],
                    "categories": cfg["categories"],
                    "runs": runs,
                    "human_stats": _compute_human_stats(votes),
                    "vote_count": len(votes),
                }
            )
            return
        body = _HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/vote":
            qs = parse_qs(parsed.query)
            suite = "v1" if (qs.get("suite") or ["v2"])[0] == "v1" else "v2"
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8")
            _append_vote(suite, json.loads(raw))
            votes = _load_votes(suite)
            self._send_json(
                {
                    "ok": True,
                    "human_stats": _compute_human_stats(votes),
                    "vote_count": len(votes),
                }
            )
            return
        self._send_json({"error": "not found"}, status=404)


def run_server(
    *, port: int = 8765, open_browser: bool = True, default_tab: str = "overview"
) -> None:
    _ensure_catalog_loaded()
    url = f"http://127.0.0.1:{port}#{default_tab}"
    server = HTTPServer(("127.0.0.1", port), _DashboardHandler)
    print(f"[DiscordBench] Dashboard listening on {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[DiscordBench] Stopped.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch the DiscordBench local web dashboard.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--tab",
        default="overview",
        choices=("overview", "categories", "inspector", "arena"),
    )
    args = parser.parse_args()
    run_server(port=args.port, open_browser=not args.no_browser, default_tab=args.tab)


if __name__ == "__main__":
    main()
