"""Opt-in reproducible MVP baseline measurements (no absolute timing gate)."""

from __future__ import annotations

import json
import os
import statistics
import time
from pathlib import Path

import mvp_support
import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("NEMU_MVP_BASELINE") != "1",
    reason="set NEMU_MVP_BASELINE=1 to record observed MVP timings",
)


def _measure(callable_) -> float:
    started = time.perf_counter()
    callable_()
    return (time.perf_counter() - started) * 1000.0


def test_mvp_baseline_is_reproducible(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_ms = _measure(lambda: mvp_support.init_project(root))
    init = mvp_support.init_project(root)
    plan_ms = _measure(lambda: mvp_support.plan_fixture(root, init))
    plan = mvp_support.plan_fixture(root, init)
    assert plan.direction_id
    build_ms = _measure(lambda: mvp_support.build_structural(root, plan.direction_id))
    built = mvp_support.build_structural(root, plan.direction_id)
    export_ms = _measure(lambda: mvp_support.export_base(root, str(built["manifest_id"])))

    # One untimed setup plus five measured observations of replay-only work.
    mvp_support.plan_fixture(root, init)
    replay_samples = [_measure(lambda: mvp_support.plan_fixture(root, init)) for _ in range(5)]
    payload = {
        "schema_version": 1,
        "python": os.sys.version.split()[0],
        "fixture": "tests/fixtures/mvp-v1/chapter.md",
        "preset": "manga",
        "backend": "fixture",
        "scenarios": [
            {"scenario": "init", "median_ms": init_ms, "samples_ms": [init_ms]},
            {"scenario": "cold_plan", "median_ms": plan_ms, "samples_ms": [plan_ms]},
            {
                "scenario": "plan_replay",
                "median_ms": statistics.median(replay_samples),
                "samples_ms": replay_samples,
            },
            {"scenario": "structural_build", "median_ms": build_ms, "samples_ms": [build_ms]},
            {"scenario": "base_export", "median_ms": export_ms, "samples_ms": [export_ms]},
        ],
        "page_count": int(built["page_count"]),
        "output_manifest_id": built["manifest_id"],
    }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    assert payload["page_count"] >= 2
