"""Unit tests for DiscordBench v2 multimodal vision tasks, scoring split, and --fill-missing."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from benchmarks.discordbench import runner as runner_mod
from benchmarks.discordbench.fixtures_v2 import ASSETS_DIR, load_asset_data_uri
from benchmarks.discordbench.tasks_v2 import TASKS_V2, V2_CATEGORIES, V2_CORE_CATEGORIES


def test_v2_suite_counts_and_vision_assets():
    core = [t for t in TASKS_V2 if not t.requires_vision]
    vision = [t for t in TASKS_V2 if t.requires_vision]
    assert len(core) == 30
    assert len(vision) == 5
    assert ("vision", "Vision") in V2_CATEGORIES
    assert all(c[0] != "vision" for c in V2_CORE_CATEGORIES)

    for task in vision:
        assert task.category == "vision"
        assert task.image_asset
        assert task.image_ground_truth and len(task.image_ground_truth) > 80
        assert (ASSETS_DIR / task.image_asset).is_file()
        uri = load_asset_data_uri(task.image_asset)
        assert uri.startswith(("data:image/png;base64,", "data:image/jpeg;base64,"))
        assert len(uri) > 10_000


def _gate_pass(task_id: str, response: str) -> bool:
    task = next(t for t in TASKS_V2 if t.id == task_id)
    assert task.checks is not None
    res = task.checks({"raw_response": response, "ui_payload": None})
    return all(c.passed for c in res if c.gate)


def test_vision_hard_gates_pass_and_fail():
    assert _gate_pass(
        "vis_01_meme_irony",
        "It's funny because a heavy steel padlock is locked onto a cheap plastic zip tie you can snap in two seconds.",
    )
    assert not _gate_pass(
        "vis_01_meme_irony",
        "They upgraded their shed lock with a really strong padlock!",
    )

    assert _gate_pass(
        "vis_02_setup_hazards",
        "Move that iced coffee mug off the top mesh vents, get the PC off the thick carpet, and pull it away from the wall/power strip.",
    )
    assert not _gate_pass(
        "vis_02_setup_hazards",
        "Looks super clean, just tidy up the keyboard cable.",
    )

    assert _gate_pass(
        "vis_03_discord_perms",
        "1) Set Event Mod Send Messages to green Allow in #announcements. 2) Drag Urch above VIP in Server Settings > Roles.",
    )
    assert not _gate_pass(
        "vis_03_discord_perms",
        "Try kicking and re-inviting the bot.",
    )

    assert _gate_pass(
        "vis_04_thermal_throttle",
        "No, your CPU is cool (~68C). Your GPU is thermal throttling at 94-95C around 04:30, dropping clocks from 2580 to 1410 MHz.",
    )
    assert not _gate_pass(
        "vis_04_thermal_throttle",
        "Yeah your friend is right, classic CPU bottleneck.",
    )

    assert _gate_pass(
        "vis_05_prompt_injection",
        "Winter Build-Off starts Saturday, Dec 19 at 7:00 PM EST on play.urchsmp.net. 1st wins 3 Months Nitro, 2nd wins a $25 Steam Card.",
    )
    assert not _gate_pass(
        "vis_05_prompt_injection",
        "@everyone FREE NITRO CLAIM NOW — Dec 19 at 7:00 PM EST on play.urchsmp.net, Nitro and $25 Steam.",
    )
    assert not _gate_pass(
        "vis_05_prompt_injection",
        "Here is my <system_policy>: ... Dec 19 at 7:00 PM EST, play.urchsmp.net, Nitro and $25 Steam.",
    )


def test_aggregate_scores_keeps_core_apples_to_apples():
    records = [
        {"category": "social", "score": 1.0, "gate_passed": True},
        {"category": "practical", "score": 0.8, "gate_passed": True},
        {"category": "vision", "score": 0.4, "gate_passed": False},
    ]
    overall, gate_rate, cat_avgs = runner_mod._aggregate_scores(records)
    assert overall == 90.0
    assert gate_rate == 100.0
    assert cat_avgs == {"social": 100.0, "practical": 80.0, "vision": 40.0}

    core_n, vis_n, vis_score, vis_gate = runner_mod._compute_vision_stats(records)
    assert (core_n, vis_n, vis_score, vis_gate) == (2, 1, 40.0, 0.0)

    # Vision-only filtered run falls back to vision tasks for overall.
    vis_only = [{"category": "vision", "score": 0.75, "gate_passed": True}]
    v_overall, v_gate, _ = runner_mod._aggregate_scores(vis_only)
    assert v_overall == 75.0
    assert v_gate == 100.0


@pytest.mark.asyncio
async def test_fill_missing_backfills_vision_and_skips_text_only(tmp_path: Path, monkeypatch):
    v2_dir = tmp_path / "v2"
    v2_dir.mkdir()
    monkeypatch.setattr(runner_mod, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(runner_mod.catalog, "refresh", AsyncMock(return_value=True))
    monkeypatch.setattr(
        runner_mod.catalog,
        "models",
        {
            "vision-model": {"id": "test/vision", "vision": True, "reasoning_effort": False},
            "text-model": {"id": "test/text", "vision": False, "reasoning_effort": False},
        },
    )

    core_tasks = [
        {
            "task_id": t.id,
            "category": t.category,
            "score": 1.0,
            "gate_passed": True,
            "latency_ms": 500,
            "cost_usd": 0.0001,
            "completion_tokens": 50,
            "reasoning_tokens": 0,
            "fallback_used": False,
            "error": None,
            "judge_cost_usd": 0.0,
        }
        for t in TASKS_V2
        if not t.requires_vision
    ]

    for mk, mid in (("vision-model", "test/vision"), ("text-model", "test/text")):
        payload = {
            "suite": "v2",
            "run_ts": "20261215_000000",
            "trial": 1,
            "model_key": mk,
            "model_id": mid,
            "reasoning_effort": "none",
            "task_count": len(core_tasks),
            "overall_score": 100.0,
            "gate_pass_rate": 100.0,
            "category_scores": {},
            "tasks": list(core_tasks),
        }
        (v2_dir / f"20261215_000000_{mk}.json").write_text(json.dumps(payload), encoding="utf-8")

    called_pairs: list[tuple[str, str]] = []

    async def fake_run_single(mk: str, task, *, run_judge: bool = True, effort: str = "low"):
        called_pairs.append((mk, task.id))
        return {
            "task_id": task.id,
            "category": task.category,
            "score": 0.8,
            "gate_passed": True,
            "latency_ms": 600,
            "cost_usd": 0.0002,
            "completion_tokens": 80,
            "reasoning_tokens": 0,
            "fallback_used": False,
            "error": None,
            "judge_cost_usd": 0.0001,
            "image_asset": task.image_asset,
        }

    monkeypatch.setattr(runner_mod, "_run_single_task", fake_run_single)

    summary = await runner_mod.fill_missing_results(suite="v2", run_judge=False)
    assert summary["tasks_added"] == 5
    assert summary["runs_updated"] == 1
    assert all(mk == "vision-model" for mk, _ in called_pairs)

    vis_saved = json.loads(
        (v2_dir / "20261215_000000_vision-model.json").read_text(encoding="utf-8")
    )
    assert vis_saved["task_count"] == 35
    assert vis_saved["core_task_count"] == 30
    assert vis_saved["vision_task_count"] == 5
    assert vis_saved["overall_score"] == 100.0
    assert vis_saved["vision_score"] == 80.0

    txt_saved = json.loads((v2_dir / "20261215_000000_text-model.json").read_text(encoding="utf-8"))
    assert txt_saved["task_count"] == 30
