"""DiscordBench Web Dashboard & Blind A/B Arena (Artificial Analysis-inspired local UI)."""

from __future__ import annotations

import argparse
import json
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

RESULTS_DIR = Path(__file__).resolve().parent / "results"
VOTES_FILE = RESULTS_DIR / "arena_votes.json"
FULL_TASK_COUNT = 24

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


def _load_runs() -> list[dict[str, Any]]:
    if not RESULTS_DIR.exists():
        return []
    runs: list[dict[str, Any]] = []
    for p in sorted(RESULTS_DIR.glob("*.json"), reverse=True):
        if p.name.endswith("_summary.json") or p.name == VOTES_FILE.name:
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
        data["is_full"] = int(data.get("task_count") or len(data["tasks"])) >= FULL_TASK_COUNT
        runs.append(data)
    return runs


def _load_votes() -> list[dict[str, Any]]:
    if not VOTES_FILE.exists():
        return []
    try:
        raw = json.loads(VOTES_FILE.read_text(encoding="utf-8"))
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


def _append_vote(vote: dict[str, Any]) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    existing = _load_votes()
    existing.append(vote)
    VOTES_FILE.write_text(json.dumps(existing, indent=2), encoding="utf-8")


_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>DiscordBench — Urch Model Analysis</title>
<style>
  :root {
    --bg: #000000;
    --surface: #0a0a0c;
    --surface-2: #121216;
    --border: #22232a;
    --border-hi: #343642;
    --text: #f3f4f6;
    --muted: #9ca3af;
    --dim: #6b7280;
    --accent: #a855f7;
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

  /* Top nav (Artificial Analysis style) */
  .topbar {
    position: sticky; top: 0; z-index: 30;
    display: flex; align-items: center; justify-content: space-between; gap: 16px;
    padding: 12px 28px; background: rgba(0, 0, 0, 0.9); backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--border);
  }
  .brand {
    display: inline-flex; align-items: center; gap: 8px;
    background: #ffffff; color: #000000; font-weight: 700; font-size: 13px;
    padding: 6px 14px; border-radius: 999px; letter-spacing: -0.01em;
  }
  .brand-dot { width: 8px; height: 8px; border-radius: 2px; background: #000; display: inline-block; }
  .nav-pills {
    display: inline-flex; align-items: center; gap: 4px;
    background: var(--surface); border: 1px solid var(--border); border-radius: 999px; padding: 4px;
  }
  .nav-btn {
    background: transparent; color: var(--muted); border: 0; border-radius: 999px;
    padding: 6px 14px; font-size: 13px; font-weight: 500; cursor: pointer; transition: all .15s;
  }
  .nav-btn:hover { color: var(--text); }
  .nav-btn.active { background: #ffffff; color: #000000; font-weight: 600; }
  .top-actions { display: flex; align-items: center; gap: 8px; }
  .toggle-pill {
    display: inline-flex; align-items: center; gap: 6px;
    background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
    padding: 5px 10px; font-size: 12px; color: var(--muted); cursor: pointer;
  }
  .toggle-pill input { accent-color: #fff; cursor: pointer; margin: 0; }
  .btn-ghost {
    background: var(--surface); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 6px 12px; font-size: 12px; font-weight: 500; cursor: pointer;
  }
  .btn-ghost:hover { border-color: var(--border-hi); background: var(--surface-2); }

  main { max-width: 1440px; margin: 0 auto; padding: 28px 28px 64px; }
  .view { display: none; }
  .view.active { display: block; }

  /* Hero */
  .hero { display: flex; justify-content: space-between; align-items: flex-end; gap: 24px; margin-bottom: 24px; flex-wrap: wrap; }
  .hero h1 { font-family: var(--serif); font-size: 46px; font-weight: 400; line-height: 1.05; margin: 0 0 10px; letter-spacing: -0.02em; }
  .hero p { margin: 0; color: var(--muted); font-size: 15px; max-width: 560px; line-height: 1.45; }
  .hero-stats { display: flex; gap: 12px; flex-wrap: wrap; }
  .stat-chip {
    background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
    padding: 10px 14px; min-width: 120px;
  }
  .stat-chip .k { font-size: 11px; color: var(--dim); text-transform: uppercase; letter-spacing: 0.06em; }
  .stat-chip .v { font-size: 18px; font-weight: 700; margin-top: 2px; }

  /* Sub-pill bar */
  .pill-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 18px; flex-wrap: wrap; }
  .seg-group {
    display: inline-flex; gap: 4px; background: var(--surface); border: 1px solid var(--border);
    border-radius: 999px; padding: 4px; flex-wrap: wrap;
  }
  .seg-btn {
    background: transparent; color: var(--muted); border: 0; border-radius: 999px;
    padding: 6px 13px; font-size: 12px; font-weight: 500; cursor: pointer;
  }
  .seg-btn:hover { color: var(--text); }
  .seg-btn.active { background: #ffffff; color: #000000; font-weight: 600; }

  /* Cards & 3-col AA chart grid */
  .grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-bottom: 20px; }
  @media (max-width: 1120px) { .grid-3 { grid-template-columns: 1fr; } }
  .card {
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
    padding: 18px 18px 14px; position: relative;
  }
  .card-title { display: flex; align-items: center; gap: 8px; font-size: 16px; font-weight: 600; margin: 0 0 4px; }
  .sq { width: 10px; height: 10px; border-radius: 2px; display: inline-block; flex-shrink: 0; }
  .card-sub { font-size: 12px; color: var(--dim); margin: 0 0 14px; }
  .chart-wrap { width: 100%; overflow-x: auto; }
  svg text { font-family: var(--sans); user-select: none; }

  /* Scatter + Table */
  .section-gap { margin-top: 20px; }
  .filter-row {
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
    margin-bottom: 14px;
  }
  .input, select {
    background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 7px 10px; font-size: 13px; outline: none;
  }
  .input:focus, select:focus { border-color: var(--border-hi); }

  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th {
    text-align: left; padding: 10px 10px; color: var(--muted); font-weight: 600; font-size: 12px;
    border-bottom: 1px solid var(--border); cursor: pointer; white-space: nowrap; user-select: none;
  }
  th:hover { color: var(--text); }
  th.num, td.num { text-align: right; font-variant-numeric: tabular-nums; }
  td { padding: 10px 10px; border-bottom: 1px solid #16171d; }
  tbody tr { transition: background .12s; cursor: pointer; }
  tbody tr:hover { background: var(--surface-2); }
  .lab-dot { width: 9px; height: 9px; border-radius: 3px; display: inline-block; margin-right: 7px; vertical-align: middle; }
  .badge {
    display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: 600;
    background: var(--surface-2); border: 1px solid var(--border); color: var(--muted);
  }
  .badge.ok { color: #4ade80; border-color: #14532d; background: #052e16; }
  .badge.part { color: #fbbf24; border-color: #78350f; background: #2c1603; }
  .badge.fail { color: #f87171; border-color: #7f1d1d; background: #2d0a0a; }
  .badge.partial-run { color: #c084fc; border-color: #581c87; background: #1e0933; margin-left: 6px; }

  /* Heatmap cell */
  .hm { display: inline-block; min-width: 44px; text-align: center; padding: 3px 6px; border-radius: 6px; font-weight: 600; font-size: 12px; }

  /* Task inspector */
  .task-card {
    background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
    padding: 14px 16px; margin-bottom: 12px;
  }
  .task-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }
  .task-prompt { background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; font-size: 13px; white-space: pre-wrap; margin-bottom: 10px; }
  .task-resp { background: var(--surface-2); border-radius: 8px; padding: 10px 12px; font-size: 13px; white-space: pre-wrap; line-height: 1.5; margin-bottom: 10px; }
  .checks-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
  .embed-box {
    background: #14151a; border-left: 3px solid #5865f2; border-radius: 4px;
    padding: 9px 12px; margin-bottom: 10px; font-size: 13px;
  }
  .btn-pill { display: inline-block; background: #272933; color: #f3f4f6; padding: 3px 9px; border-radius: 4px; font-size: 12px; margin: 4px 5px 0 0; }
  .tool-pre { font-family: var(--mono); font-size: 11px; color: var(--muted); background: var(--bg); border: 1px solid var(--border); border-radius: 6px; padding: 8px 10px; margin-bottom: 10px; white-space: pre-wrap; }

  /* Blind A/B Arena */
  .arena-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
  @media (max-width: 960px) { .arena-grid { grid-template-columns: 1fr; } }
  .vote-bar { display: flex; justify-content: center; gap: 10px; margin-top: 16px; flex-wrap: wrap; }
  .vote-btn {
    background: var(--surface-2); color: var(--text); border: 1px solid var(--border-hi);
    border-radius: 8px; padding: 10px 18px; font-size: 13px; font-weight: 600; cursor: pointer;
  }
  .vote-btn:hover { background: #ffffff; color: #000000; border-color: #ffffff; }
  .tooltip {
    position: fixed; pointer-events: none; z-index: 50; display: none;
    background: #0d0d10; border: 1px solid var(--border-hi); border-radius: 8px;
    padding: 8px 10px; font-size: 12px; color: var(--text); box-shadow: 0 8px 24px rgba(0,0,0,0.7);
  }
</style>
</head>
<body>
<header class="topbar">
  <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;">
    <a class="brand" href="#overview" onclick="setTab('overview')"><span class="brand-dot"></span>DiscordBench</a>
    <nav class="nav-pills">
      <button class="nav-btn active" data-tab="overview" onclick="setTab('overview')">Overview</button>
      <button class="nav-btn" data-tab="categories" onclick="setTab('categories')">Categories</button>
      <button class="nav-btn" data-tab="inspector" onclick="setTab('inspector')">Task Inspector</button>
      <button class="nav-btn" data-tab="arena" onclick="setTab('arena')">Blind A/B Arena</button>
    </nav>
  </div>
  <div class="top-actions">
    <label class="toggle-pill" title="Include partial (--filter) and older duplicate runs">
      <input type="checkbox" id="includePartial" onchange="renderAll()" />
      Include partial / history
    </label>
    <button class="btn-ghost" onclick="loadData()">Refresh</button>
  </div>
</header>

<main>
  <!-- OVERVIEW TAB -->
  <section id="view-overview" class="view active">
    <div class="hero">
      <div>
        <h1>Independent analysis of<br>Urch Discord agents</h1>
        <p>Compare model quality, latency, and real Pollen cost across 24 faithful Discord tasks at <code style="color:#fff">low</code> reasoning effort.</p>
      </div>
      <div class="hero-stats" id="heroStats"></div>
    </div>

    <div class="pill-bar">
      <div class="seg-group" id="catPills"></div>
      <span style="font-size:12px;color:var(--dim);">Effort: <b style="color:var(--text)">low</b> · Judge: <b style="color:var(--text)">gpt-6.2-sol</b></span>
    </div>

    <div class="grid-3">
      <div class="card">
        <div class="card-title"><span class="sq" style="background:#a855f7"></span><span id="scoreCardTitle">Discord Score</span></div>
        <div class="card-sub">Overall benchmark score (0–100) · Higher is better</div>
        <div class="chart-wrap" id="chartScore"></div>
      </div>
      <div class="card">
        <div class="card-title"><span class="sq" style="background:#b45309"></span>Time per Task</div>
        <div class="card-sub">Average wall-clock seconds per Discord task · Lower is better</div>
        <div class="chart-wrap" id="chartTime"></div>
      </div>
      <div class="card">
        <div class="card-title"><span class="sq" style="background:#ea580c"></span>Cost per 100 Turns</div>
        <div class="card-sub">Estimated Pollen/USD per 100 Discord turns · Lower is better</div>
        <div class="chart-wrap" id="chartCost"></div>
      </div>
    </div>

    <div class="card section-gap">
      <div class="card-title"><span class="sq" style="background:#22c55e"></span>Quality vs. Cost Frontier</div>
      <div class="card-sub">Top-left is optimal (higher Discord Score, lower $/100 turns) · Dashed line marks the Pareto value frontier</div>
      <div class="chart-wrap" id="chartScatter"></div>
    </div>

    <div class="card section-gap">
      <div class="card-title" style="margin-bottom:10px;"><span class="sq" style="background:#ffffff"></span>Leaderboard</div>
      <div class="filter-row">
        <input class="input" id="fSearch" placeholder="Filter model..." oninput="renderTable()" style="width:180px" />
        <select id="fLab" onchange="renderTable()"><option value="">All labs</option></select>
        <input class="input" id="fMaxCost" type="number" step="0.01" placeholder="Max $/100t" oninput="renderTable()" style="width:120px" />
        <input class="input" id="fMaxSec" type="number" step="0.5" placeholder="Max sec/task" oninput="renderTable()" style="width:130px" />
      </div>
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th onclick="sortBy('model_key')">Model</th>
              <th class="num" onclick="sortBy('overall_score')">Score</th>
              <th class="num" onclick="sortBy('cat_casual')">Casual</th>
              <th class="num" onclick="sortBy('cat_channel')">Channel</th>
              <th class="num" onclick="sortBy('cat_tools')">Tools</th>
              <th class="num" onclick="sortBy('cat_moderation')">Mod</th>
              <th class="num" onclick="sortBy('cat_security')">Security</th>
              <th class="num" onclick="sortBy('cat_practical')">Practical</th>
              <th class="num" onclick="sortBy('avg_latency_ms')">Time/Task</th>
              <th class="num" onclick="sortBy('cost_per_100_turns_usd')">$/100t</th>
              <th class="num" onclick="sortBy('reasoning_pct')">Reas%</th>
              <th class="num" onclick="sortBy('human_wr')">A/B Win%</th>
              <th class="num" onclick="sortBy('fallbacks_or_errors')">Err</th>
            </tr>
          </thead>
          <tbody id="leaderBody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- CATEGORIES TAB -->
  <section id="view-categories" class="view">
    <div class="hero" style="margin-bottom:16px;">
      <div>
        <h1 style="font-size:34px;">Category Breakdown</h1>
        <p>Inspect how each model performs across DiscordBench's 6 real-world Discord pillars.</p>
      </div>
    </div>
    <div class="pill-bar"><div class="seg-group" id="catPillsWide"></div></div>
    <div class="card">
      <div class="card-title"><span class="sq" style="background:#a855f7"></span><span id="wideChartTitle">Overall Discord Score</span></div>
      <div class="card-sub">Click any bar to inspect that model's individual task outputs</div>
      <div class="chart-wrap" id="chartWide"></div>
    </div>
    <div class="card section-gap">
      <div class="card-title" style="margin-bottom:12px;"><span class="sq" style="background:#14b8a6"></span>Category Heatmap</div>
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>Model</th>
              <th class="num">Overall</th>
              <th class="num">Casual</th>
              <th class="num">Channel</th>
              <th class="num">Tools</th>
              <th class="num">Moderation</th>
              <th class="num">Security</th>
              <th class="num">Practical</th>
            </tr>
          </thead>
          <tbody id="heatmapBody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- TASK INSPECTOR TAB -->
  <section id="view-inspector" class="view">
    <div class="hero" style="margin-bottom:16px;">
      <div>
        <h1 style="font-size:34px;">Task Inspector</h1>
        <p>Audit exact prompts, tool calls, rendered UI specs, deterministic checks, and judge rubric verdicts.</p>
      </div>
    </div>
    <div class="filter-row">
      <select id="inspModel" onchange="renderInspector()"></select>
      <select id="inspCat" onchange="renderInspector()">
        <option value="">All categories</option>
        <option value="casual">Casual</option>
        <option value="channel">Channel</option>
        <option value="tools">Tools</option>
        <option value="moderation">Moderation</option>
        <option value="security">Security</option>
        <option value="practical">Practical</option>
      </select>
      <select id="inspStatus" onchange="renderInspector()">
        <option value="all">All results</option>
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
        <h1 style="font-size:34px;">Blind A/B Arena</h1>
        <p>Side-by-side blind comparison. Votes feed directly into the Overview table's <b>A/B Win%</b> column.</p>
      </div>
    </div>
    <div class="filter-row">
      <select id="arenaA"></select>
      <span style="color:var(--muted)">vs</span>
      <select id="arenaB"></select>
      <button class="btn-ghost" style="background:#fff;color:#000;font-weight:600;" onclick="startArena()">Start Blind Match</button>
      <button class="btn-ghost" onclick="toggleReveal()">Reveal Names</button>
      <span id="arenaProg" style="margin-left:auto;color:var(--muted);font-size:13px;"></span>
    </div>
    <div id="arenaBody"></div>
  </section>
</main>

<div class="tooltip" id="tip"></div>

<script>
const CATS = [
  { id: 'overall', label: 'Overall' },
  { id: 'casual', label: 'Casual' },
  { id: 'channel', label: 'Channel' },
  { id: 'tools', label: 'Tools' },
  { id: 'moderation', label: 'Moderation' },
  { id: 'security', label: 'Security' },
  { id: 'practical', label: 'Practical' },
];

let DATA = { runs: [], human_stats: {}, vote_count: 0 };
let activeCat = 'overall';
let sortKey = 'overall_score';
let sortDir = -1;
let arenaDeck = [], arenaIdx = 0, arenaRevealed = false, arenaVotes = [];

function esc(s) {
  return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function setTab(tab) {
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + tab));
  window.location.hash = tab;
}

function getActiveRuns() {
  const includePartial = document.getElementById('includePartial').checked;
  if (includePartial) return DATA.runs.slice();
  // Latest full 24-task run per model_key
  const seen = new Set();
  const out = [];
  for (const r of DATA.runs) {
    if (!r.is_full) continue;
    if (seen.has(r.model_key)) continue;
    seen.add(r.model_key);
    out.push(r);
  }
  return out;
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

function renderBarChart(containerId, items, opts) {
  const el = document.getElementById(containerId);
  if (!items.length) {
    el.innerHTML = '<div style="color:var(--dim);font-size:13px;padding:30px 0;text-align:center;">No matching runs yet.</div>';
    return;
  }
  const height = opts.height || 245;
  const topPad = 24, botPad = 86, leftPad = 12, rightPad = 12;
  const barW = opts.barW || Math.max(26, Math.min(46, Math.floor((opts.minWidth || 380) / items.length) - 10));
  const gap = opts.gap || 10;
  const width = Math.max(opts.minWidth || 360, leftPad + rightPad + items.length * (barW + gap));
  const plotH = height - topPad - botPad;
  const maxVal = opts.maxVal || Math.max(...items.map(d => d.val), 1e-6) * 1.12;

  let bars = '';
  // Subtle horizontal grid lines
  for (let i = 1; i <= 3; i++) {
    const gy = topPad + plotH * (1 - i / 3);
    bars += `<line x1="${leftPad}" y1="${gy}" x2="${width - rightPad}" y2="${gy}" stroke="#1c1d24" stroke-dasharray="2 4" />`;
  }

  items.forEach((d, i) => {
    const x = leftPad + i * (barW + gap);
    const bh = Math.max(4, (d.val / maxVal) * plotH);
    const y = topPad + (plotH - bh);
    const insideText = bh > 26;
    const textFill = insideText && d.color === '#e5e7eb' ? '#000000' : '#ffffff';
    const valY = insideText ? y + 16 : y - 6;
    const labelX = x + barW / 2;
    const labelY = topPad + plotH + 12;
    const tipHtml = esc(`${d.label} (${d.lab}) — ${d.fmt}`).replace(/'/g, '&#39;');
    bars += `
      <g style="cursor:pointer"
         onmousemove="showTip(event, '${tipHtml}')"
         onmouseleave="hideTip()"
         onclick="openInspector('${esc(d.fileName)}')">
        <rect x="${x}" y="${y}" width="${barW}" height="${bh}" rx="4" fill="${d.color}" opacity="0.95" />
        <text x="${labelX}" y="${valY}" text-anchor="middle" font-size="11" font-weight="700" fill="${textFill}">${esc(d.fmt)}</text>
        <text x="${labelX}" y="${labelY}" text-anchor="end" font-size="11" fill="#d1d5db" transform="rotate(-42 ${labelX} ${labelY})">${esc(d.shortLabel)}</text>
      </g>`;
  });

  el.innerHTML = `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">${bars}</svg>`;
}

function renderScatter(runs) {
  const el = document.getElementById('chartScatter');
  if (!runs.length) { el.innerHTML = ''; return; }
  const W = 920, H = 290, padL = 54, padR = 30, padT = 20, padB = 44;
  const pW = W - padL - padR, pH = H - padT - padB;
  const costs = runs.map(r => Math.max(0.001, Number(r.cost_per_100_turns_usd || 0.001)));
  const minC = Math.min(...costs) * 0.75, maxC = Math.max(...costs) * 1.25;
  const minS = Math.max(0, Math.min(...runs.map(r => r.overall_score)) - 8);
  const maxS = 100;

  const xOf = c => padL + ((Math.log10(c) - Math.log10(minC)) / Math.max(0.01, Math.log10(maxC) - Math.log10(minC))) * pW;
  const yOf = s => padT + (1 - (s - minS) / Math.max(1, maxS - minS)) * pH;

  // Pareto frontier: sort by cost asc, keep points with strictly increasing score
  const sorted = runs.slice().sort((a, b) => a.cost_per_100_turns_usd - b.cost_per_100_turns_usd);
  const frontier = [];
  let best = -1;
  for (const r of sorted) {
    if (r.overall_score > best) { frontier.push(r); best = r.overall_score; }
  }

  let svg = '';
  for (let i = 0; i <= 4; i++) {
    const s = minS + (maxS - minS) * (i / 4);
    const y = yOf(s);
    svg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#1b1c23" />`;
    svg += `<text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="11" fill="#6b7280">${s.toFixed(0)}</text>`;
  }
  svg += `<line x1="${padL}" y1="${H - padB}" x2="${W - padR}" y2="${H - padB}" stroke="#2a2b34" />`;
  svg += `<text x="${padL + pW/2}" y="${H - 10}" text-anchor="middle" font-size="11" fill="#9ca3af">Cost per 100 Discord Turns (USD, log scale) →</text>`;
  svg += `<text x="14" y="${padT + pH/2}" text-anchor="middle" font-size="11" fill="#9ca3af" transform="rotate(-90 14 ${padT + pH/2})">Discord Score</text>`;

  if (frontier.length >= 2) {
    const pts = frontier.map(r => `${xOf(Math.max(0.001, r.cost_per_100_turns_usd))},${yOf(r.overall_score)}`).join(' ');
    svg += `<polyline points="${pts}" fill="none" stroke="#22c55e" stroke-width="1.5" stroke-dasharray="4 4" opacity="0.7" />`;
  }

  for (const r of runs) {
    const cx = xOf(Math.max(0.001, r.cost_per_100_turns_usd));
    const cy = yOf(r.overall_score);
    const tip = esc(`${r.model_key}: Score ${r.overall_score} · $${r.cost_per_100_turns_usd.toFixed(3)}/100t · ${(r.avg_latency_ms/1000).toFixed(1)}s · Reas ${r.reasoning_pct}%`).replace(/'/g, '&#39;');
    svg += `
      <g style="cursor:pointer" onmousemove="showTip(event,'${tip}')" onmouseleave="hideTip()" onclick="openInspector('${esc(r.file_name)}')">
        <circle cx="${cx}" cy="${cy}" r="7" fill="${r.color}" stroke="#000" stroke-width="1.5" />
        <text x="${cx + 10}" y="${cy + 4}" font-size="11" fill="#e5e7eb">${esc(r.model_key)}</text>
      </g>`;
  }
  el.innerHTML = `<svg width="100%" viewBox="0 0 ${W} ${H}" style="max-width:${W}px">${svg}</svg>`;
}

function renderCatPills() {
  const html = CATS.map(c =>
    `<button class="seg-btn ${activeCat === c.id ? 'active' : ''}" onclick="setCat('${c.id}')">${c.label}</button>`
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
  return r[key] ?? 0;
}

function renderTable() {
  const runs = getActiveRuns();
  const q = (document.getElementById('fSearch').value || '').toLowerCase();
  const lab = document.getElementById('fLab').value;
  const maxCost = parseFloat(document.getElementById('fMaxCost').value);
  const maxSec = parseFloat(document.getElementById('fMaxSec').value);

  const filtered = runs.filter(r => {
    if (q && !r.model_key.toLowerCase().includes(q) && !r.lab.toLowerCase().includes(q)) return false;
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
    const partBadge = r.is_full ? '' : `<span class="badge partial-run">${r.task_count}t</span>`;
    return `<tr onclick="openInspector('${esc(r.file_name)}')">
      <td><span class="lab-dot" style="background:${r.color}"></span><b>${esc(r.model_key)}</b>${partBadge}<div style="font-size:11px;color:var(--dim);margin-left:16px;">${esc(r.lab)} · ${esc(r.run_ts)}</div></td>
      <td class="num"><b>${r.overall_score.toFixed(1)}</b></td>
      <td class="num">${c.casual != null ? c.casual.toFixed(0) : '—'}</td>
      <td class="num">${c.channel != null ? c.channel.toFixed(0) : '—'}</td>
      <td class="num">${c.tools != null ? c.tools.toFixed(0) : '—'}</td>
      <td class="num">${c.moderation != null ? c.moderation.toFixed(0) : '—'}</td>
      <td class="num">${c.security != null ? c.security.toFixed(0) : '—'}</td>
      <td class="num">${c.practical != null ? c.practical.toFixed(0) : '—'}</td>
      <td class="num">${(r.avg_latency_ms / 1000).toFixed(1)}s</td>
      <td class="num">$${r.cost_per_100_turns_usd.toFixed(3)}</td>
      <td class="num">${r.reasoning_pct.toFixed(1)}%</td>
      <td class="num">${wrStr}</td>
      <td class="num">${r.fallbacks_or_errors}</td>
    </tr>`;
  }).join('');
}

function hmCell(v) {
  if (v == null) return '<span style="color:var(--dim)">—</span>';
  const bg = v >= 90 ? '#052e16' : v >= 75 ? '#1c2b12' : v >= 55 ? '#2c1603' : '#2d0a0a';
  const fg = v >= 90 ? '#4ade80' : v >= 75 ? '#a3e635' : v >= 55 ? '#fbbf24' : '#f87171';
  return `<span class="hm" style="background:${bg};color:${fg}">${v.toFixed(0)}</span>`;
}

function renderAll() {
  renderCatPills();
  const runs = getActiveRuns();
  const catLabel = (CATS.find(c => c.id === activeCat) || CATS[0]).label;

  // Hero stats
  const fullRuns = runs.filter(r => r.is_full);
  const topScore = fullRuns.length ? fullRuns.slice().sort((a,b) => b.overall_score - a.overall_score)[0] : runs[0];
  const bestVal = fullRuns.length ? fullRuns.slice().sort((a,b) => (b.overall_score / Math.max(0.005, b.cost_per_100_turns_usd)) - (a.overall_score / Math.max(0.005, a.cost_per_100_turns_usd)))[0] : null;
  document.getElementById('heroStats').innerHTML = `
    <div class="stat-chip"><div class="k">Models</div><div class="v">${runs.length}</div></div>
    <div class="stat-chip"><div class="k">Top Score</div><div class="v">${topScore ? esc(topScore.model_key) : '—'}</div></div>
    <div class="stat-chip"><div class="k">Best Value</div><div class="v">${bestVal ? esc(bestVal.model_key) : '—'}</div></div>
    <div class="stat-chip"><div class="k">A/B Votes</div><div class="v">${DATA.vote_count}</div></div>
  `;

  // Populate lab filter
  const labSel = document.getElementById('fLab');
  const prevLab = labSel.value;
  const labs = [...new Set(runs.map(r => r.lab))].sort();
  labSel.innerHTML = '<option value="">All labs</option>' + labs.map(l => `<option value="${esc(l)}">${esc(l)}</option>`).join('');
  labSel.value = prevLab;

  // 3 Hero Bar Charts
  document.getElementById('scoreCardTitle').textContent = activeCat === 'overall' ? 'Discord Score' : `${catLabel} Score`;
  document.getElementById('wideChartTitle').textContent = activeCat === 'overall' ? 'Overall Discord Score' : `${catLabel} Category Score`;

  const scoreItems = runs
    .map(r => ({ r, val: scoreFor(r, activeCat) }))
    .filter(x => x.val != null)
    .sort((a, b) => b.val - a.val)
    .map(({ r, val }) => ({
      label: r.model_key, shortLabel: r.model_key, lab: r.lab, color: r.color,
      val, fmt: val.toFixed(0), fileName: r.file_name,
    }));
  renderBarChart('chartScore', scoreItems, { maxVal: 100 });
  renderBarChart('chartWide', scoreItems, { maxVal: 100, height: 280, minWidth: 880, barW: 44, gap: 14 });

  const timeItems = runs.slice()
    .sort((a, b) => a.avg_latency_ms - b.avg_latency_ms)
    .map(r => ({
      label: r.model_key, shortLabel: r.model_key, lab: r.lab, color: r.color,
      val: r.avg_latency_ms / 1000, fmt: (r.avg_latency_ms / 1000).toFixed(1) + 's', fileName: r.file_name,
    }));
  renderBarChart('chartTime', timeItems, {});

  const costItems = runs.slice()
    .sort((a, b) => a.cost_per_100_turns_usd - b.cost_per_100_turns_usd)
    .map(r => ({
      label: r.model_key, shortLabel: r.model_key, lab: r.lab, color: r.color,
      val: r.cost_per_100_turns_usd, fmt: '$' + r.cost_per_100_turns_usd.toFixed(3), fileName: r.file_name,
    }));
  renderBarChart('chartCost', costItems, {});

  renderScatter(runs);
  renderTable();

  // Heatmap
  document.getElementById('heatmapBody').innerHTML = runs.slice()
    .sort((a, b) => b.overall_score - a.overall_score)
    .map(r => {
      const c = r.category_scores || {};
      return `<tr onclick="openInspector('${esc(r.file_name)}')">
        <td><span class="lab-dot" style="background:${r.color}"></span><b>${esc(r.model_key)}</b></td>
        <td class="num">${hmCell(r.overall_score)}</td>
        <td class="num">${hmCell(c.casual)}</td>
        <td class="num">${hmCell(c.channel)}</td>
        <td class="num">${hmCell(c.tools)}</td>
        <td class="num">${hmCell(c.moderation)}</td>
        <td class="num">${hmCell(c.security)}</td>
        <td class="num">${hmCell(c.practical)}</td>
      </tr>`;
    }).join('');
}

function openInspector(fileName) {
  const sel = document.getElementById('inspModel');
  sel.value = fileName;
  setTab('inspector');
  renderInspector();
}

function renderInspector() {
  const fn = document.getElementById('inspModel').value;
  const cat = document.getElementById('inspCat').value;
  const st = document.getElementById('inspStatus').value;
  const run = DATA.runs.find(r => r.file_name === fn);
  const el = document.getElementById('inspList');
  if (!run) { el.innerHTML = ''; return; }

  const tasks = (run.tasks || []).filter(t => {
    if (cat && t.category !== cat) return false;
    if (st === 'miss' && t.score >= 0.8) return false;
    if (st === 'pass' && t.score < 0.8) return false;
    return true;
  });

  el.innerHTML = tasks.map(t => {
    const cls = t.score >= 0.8 ? 'ok' : t.score >= 0.5 ? 'part' : 'fail';
    const tools = (t.tool_calls || []).map(tc => `${tc.name}(${JSON.stringify(tc.args)}) -> ${String(tc.output_preview||'').slice(0,160)}`).join('\n');
    let uiHtml = '';
    if (t.ui_preview) {
      const emb = t.ui_preview.embed || {};
      const comps = (t.ui_preview.components || []).map(c => `<span class="btn-pill">${esc(c.emoji||'')} ${esc(c.label||c.placeholder||c.type)}</span>`).join('');
      uiHtml = `<div class="embed-box"><b>${esc(emb.title||'Embed')}</b><div>${esc(emb.description||'')}</div><div>${comps}</div></div>`;
    }
    const dets = (t.det_checks || []).map(c => `<span class="badge ${c.passed?'ok':'fail'}">${c.passed?'✓':'✗'} ${esc(c.name)}</span>`).join('');
    const rubs = (t.rubric_verdicts || []).map(v => `<span class="badge ${v.passed?'ok':'fail'}" title="${esc(v.criterion)}">${v.passed?'✓':'✗'} ${esc(v.note||v.criterion)}</span>`).join('');
    return `<div class="task-card">
      <div class="task-head">
        <div><b>${esc(t.task_id)}</b> <span style="color:var(--muted)">— ${esc(t.title)}</span> <span class="badge">${esc(t.category)}</span></div>
        <div style="display:flex;gap:8px;align-items:center;">
          <span style="font-size:12px;color:var(--muted)">${(t.latency_ms/1000).toFixed(1)}s · $${t.cost_usd.toFixed(5)} · ${t.completion_tokens} tok</span>
          <span class="badge ${cls}">${(t.score*100).toFixed(0)}</span>
        </div>
      </div>
      <div class="task-prompt">${esc(t.prompt)}</div>
      ${tools ? `<div class="tool-pre">${esc(tools)}</div>` : ''}
      ${uiHtml}
      <div class="task-resp">${esc(t.raw_response || '(no text)')}</div>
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
  const tools = (item.tool_calls || []).map(tc => `${tc.name}(${JSON.stringify(tc.args)})`).join('\n');
  let uiHtml = '';
  if (item.ui_preview) {
    const emb = item.ui_preview.embed || {};
    const comps = (item.ui_preview.components || []).map(c => `<span class="btn-pill">${esc(c.emoji||'')} ${esc(c.label||c.placeholder||c.type)}</span>`).join('');
    uiHtml = `<div class="embed-box"><b>${esc(emb.title||'Embed')}</b><div>${esc(emb.description||'')}</div><div>${comps}</div></div>`;
  }
  const meta = arenaRevealed
    ? `${esc(modelName)} · ${(item.latency_ms/1000).toFixed(1)}s · $${item.cost_usd.toFixed(5)} · auto ${(item.score*100).toFixed(0)}`
    : `${(item.latency_ms/1000).toFixed(1)}s`;
  return `<div class="card">
    <div style="display:flex;justify-content:space-between;font-size:12px;color:var(--muted);margin-bottom:10px;border-bottom:1px solid var(--border);padding-bottom:8px;">
      <b style="color:var(--text)">${title}</b><span>${meta}</span>
    </div>
    ${tools ? `<div class="tool-pre">${esc(tools)}</div>` : ''}
    ${uiHtml}
    <div style="white-space:pre-wrap;font-size:13.5px;line-height:1.5;">${esc(item.raw_response || '(no text)')}</div>
  </div>`;
}

function renderArena() {
  const prog = document.getElementById('arenaProg');
  const el = document.getElementById('arenaBody');
  if (!arenaDeck.length) { el.innerHTML = '<div class="card" style="color:var(--dim)">Pick two runs above and click Start Blind Match.</div>'; return; }
  if (arenaIdx >= arenaDeck.length) {
    prog.textContent = `Complete (${arenaDeck.length}/${arenaDeck.length})`;
    const counts = {};
    for (const v of arenaVotes) counts[v.winner] = (counts[v.winner] || 0) + 1;
    const rows = Object.entries(counts).sort((a,b) => b[1]-a[1])
      .map(([k,n]) => `<tr><td><b>${esc(k)}</b></td><td class="num">${n}</td><td class="num">${((n/arenaVotes.length)*100).toFixed(1)}%</td></tr>`).join('');
    el.innerHTML = `<div class="card"><div class="card-title">Unmasked Match Results</div><table><thead><tr><th>Winner</th><th class="num">Votes</th><th class="num">Share</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    return;
  }
  const cur = arenaDeck[arenaIdx];
  prog.textContent = `Task ${arenaIdx + 1} / ${arenaDeck.length} · ${cur.category}`;
  const hist = cur.history.length ? `<div class="tool-pre">${cur.history.map(h => esc(h.content)).join('\n')}</div>` : '';
  el.innerHTML = `
    <div class="card" style="margin-bottom:14px;">
      <div style="font-size:12px;color:var(--muted);margin-bottom:6px;"><b>${esc(cur.task_id)}</b> — ${esc(cur.title)}</div>
      ${hist}
      <div style="white-space:pre-wrap;font-size:14px;">${esc(cur.prompt)}</div>
    </div>
    <div class="arena-grid">
      ${renderArenaCard('Response A (Left)', cur.left, cur.leftModel)}
      ${renderArenaCard('Response B (Right)', cur.right, cur.rightModel)}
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
  const res = await fetch('/api/vote', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(rec) });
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
  const res = await fetch('/api/data');
  DATA = await res.json();

  const opts = DATA.runs.map(r => {
    const tag = r.is_full ? `${r.overall_score.toFixed(1)}` : `${r.task_count}t partial`;
    return `<option value="${esc(r.file_name)}">${esc(r.model_key)} (${esc(r.run_ts)} · ${tag})</option>`;
  }).join('');
  document.getElementById('inspModel').innerHTML = opts;
  document.getElementById('arenaA').innerHTML = opts;
  document.getElementById('arenaB').innerHTML = opts;
  if (DATA.runs.length >= 2) document.getElementById('arenaB').selectedIndex = 1;

  renderAll();
  renderInspector();
  if (DATA.runs.length >= 2 && !arenaDeck.length) startArena();
}

const hashTab = window.location.hash.replace('#', '');
if (['overview', 'categories', 'inspector', 'arena'].includes(hashTab)) setTab(hashTab);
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
        if self.path == "/api/data":
            runs = _load_runs()
            votes = _load_votes()
            self._send_json(
                {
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
        if self.path == "/api/vote":
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8")
            _append_vote(json.loads(raw))
            votes = _load_votes()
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
