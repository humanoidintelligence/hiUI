"""The Bench page's reader of hiBench result files (hiui.bench.results) and its read-only API."""

import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from hiui.bench import results as bench
from hiui.server import create_app


def _meta(tasks=(0, 1), trials=2, finished=None):
    m = {"schema_version": 1,
         "spec": {"benchmark": "reach", "benchmark_version": "1", "options": {},
                  "policy": "idle", "policy_options": {}, "trials": trials, "max_steps": None},
         "task_ids": list(tasks), "suite_task_ids": list(tasks), "groups": {},
         "versions": {"hibench": "0.0.4"}, "host": "box", "started": "2026-12-16T01:00:00Z"}
    if finished:
        m["finished"] = finished
    return m


def _rec(task, trial, success, ended=None, steps=10):
    return {"task_id": task, "trial": trial, "seed": task * 100 + trial, "steps": steps,
            "success": success, "reward": 1.0 if success else 0.0, "wall_s": 0.5,
            "ended": ended or ("success" if success else "max_steps"), "error": "",
            "self_success": None, "self_summary": "", "self_metrics": {}, "sim_s": 1.0,
            "metrics": {}, "action_modes": ["position"]}


def _log(path, meta, records, cut=False):
    lines = [json.dumps({"header": meta})] + [json.dumps(r) for r in records]
    text = "\n".join(lines) + "\n"
    if cut:
        text += '{"task_id": 1, "tri'   # a write cut short
    path.write_text(text)


def _summary(path, meta, records):
    tasks = {}
    for r in records:
        tasks.setdefault(r["task_id"], []).append(r)
    per_task = []
    for tid in meta["task_ids"]:
        rs = tasks.get(tid, [])
        wins = sum(r["success"] for r in rs)
        n = meta["spec"]["trials"]
        per_task.append({"task_id": tid, "name": f"task{tid}", "instruction": f"reach {tid}",
                         "episodes": n, "successes": wins, "success_rate": wins / n,
                         "success_ci95": bench.wilson(wins, n), "metrics": {}})
    path.write_text(json.dumps({
        "benchmark": "reach", "episodes": len(records), "successes": 0, "success_rate": 0,
        "metrics": {}, "action_modes": ["position"],
        "summary": {"complete": True, "tasks": 2, "tasks_complete": 2, "tasks_expected": 2,
                    "episodes": 4, "micro_success_rate": 0.75, "micro_ci95": [0.3, 0.95],
                    "macro_success_rate": 0.75, "macro_ci95": [0.4, 1.0]},
        "groups": {}, "meta": {**meta, "finished": "2026-12-16T01:05:00Z"},
        "per_task": per_task, "per_episode": records}))


@pytest.fixture
def root(tmp_path):
    done = [_rec(0, 0, True), _rec(0, 1, True), _rec(1, 0, False), _rec(1, 1, True)]
    (tmp_path / "a").mkdir()
    _summary(tmp_path / "a" / "full.json", _meta(), done)
    _log(tmp_path / "a" / "full.episodes.jsonl", _meta(), done)
    # Running: a log, no summary, two of four episodes, a half-written last line.
    _log(tmp_path / "live.episodes.jsonl", _meta(), [_rec(0, 0, True), _rec(0, 1, False)],
         cut=True)
    (tmp_path / "notes.json").write_text('{"hello": 1}')   # not a run
    return tmp_path


def test_list_finds_runs_and_skips_other_json(root):
    runs = {r["id"]: r for r in bench.ResultsRoot(root).list()}
    assert set(runs) == {"a/full", "live"}
    assert runs["a/full"]["state"] == "finished"
    assert runs["a/full"]["summary"]["macro_success_rate"] == 0.75
    assert runs["live"]["state"] == "running"
    assert runs["live"]["episodes"] == 2 and runs["live"]["episodes_expected"] == 4


def test_partial_run_has_no_average(root):
    r = bench.ResultsRoot(root).run("live").load(full=True)
    assert r["summary"]["complete"] is False
    assert r["summary"]["micro_success_rate"] is None and r["summary"]["macro_success_rate"] is None
    assert r["summary"]["tasks_complete"] == 1 and r["summary"]["tasks_expected"] == 2
    t0 = r["tasks"][0]
    assert t0["episodes"] == 2 and t0["successes"] == 1 and t0["complete"]
    assert r["tasks"][1]["episodes"] == 0 and r["tasks"][1]["success_rate"] is None


def test_cut_last_line_is_dropped(root):
    meta, recs = bench.read_log(root / "live.episodes.jsonl")
    assert meta["spec"]["benchmark"] == "reach" and len(recs) == 2


def test_resumed_log_counts_each_episode_once(tmp_path):
    recs = [_rec(0, 0, False), _rec(0, 0, True), _rec(0, 1, True)]
    _log(tmp_path / "r.episodes.jsonl", _meta(tasks=(0,)), recs)
    r = bench.ResultsRoot(tmp_path).run("r").load(full=True)
    assert r["episodes"] == 2
    assert r["summary"]["complete"] and r["summary"]["micro_success_rate"] == 1.0


def test_old_log_is_stopped_not_running(root):
    log = root / "live.episodes.jsonl"
    old = time.time() - bench.LIVE_S - 10
    os.utime(log, (old, old))
    assert bench.ResultsRoot(root).run("live").load()["state"] == "stopped"


def test_wilson_matches_hibench():
    # hiBench stats.wilson_interval(5, 5) = (0.5655..., 1.0)
    lo, hi = bench.wilson(5, 5)
    assert abs(lo - 0.56551) < 1e-4 and hi == 1.0
    assert bench.wilson(0, 0) == [0.0, 1.0]


def test_ids_outside_root_are_refused(root, tmp_path_factory):
    outside = tmp_path_factory.mktemp("out")
    _log(outside / "x.episodes.jsonl", _meta(), [])
    (root / "link.episodes.jsonl").symlink_to(outside / "x.episodes.jsonl")
    rr = bench.ResultsRoot(root)
    assert "link" not in {r["id"] for r in rr.list()}
    for bad in ("../out/x", "/etc/passwd", "a/../live", "", "a//full"):
        assert rr.run(bad) is None


def test_strings_are_cut(tmp_path):
    rec = {**_rec(0, 0, False, ended="error"), "error": "E" * 5000}
    _log(tmp_path / "e.episodes.jsonl", _meta(tasks=(0,), trials=1), [rec])
    ep = bench.ResultsRoot(tmp_path).run("e").load(full=True)["per_episode"][0]
    assert len(ep["error"]) == bench.TEXT_MAX and ep["ended"] == "error"


def test_api(root):
    c = TestClient(create_app(results=bench.ResultsRoot(root)))
    runs = c.get("/api/bench/runs").json()
    assert {r["id"] for r in runs["runs"]} == {"a/full", "live"}
    r = c.get("/api/bench/runs/a/full").json()
    assert r["tasks"][1]["successes"] == 1 and len(r["per_episode"]) == 4
    assert r["ended_counts"]["success"] == 3
    assert c.get("/api/bench/runs/nope").status_code == 404
    assert c.get("/api/bench/runs/..%2F..%2Fetc").status_code == 404


def test_api_without_root():
    c = TestClient(create_app())
    assert c.get("/api/bench/runs").json() == {"root": None, "runs": []}
    assert c.get("/api/bench/runs/x").status_code == 404


def test_missing_root_lists_nothing(tmp_path):
    assert bench.ResultsRoot(tmp_path / "none").list() == []
