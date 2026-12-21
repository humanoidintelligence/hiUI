"""The robot picker's benchmark section (hiui.bench.catalog): hibench describe / tasks parsing,
the cards, and one episode started with the hiui_agent policy, on a fake hibench."""

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hiui.bench import catalog
from hiui.bench import run as benchrun
from hiui.server import create_app
from test_benchrun import fake as fake_fixture

fake = fake_fixture   # the fake hibench (tests/test_benchrun.py)

TASKS_TEXT = """\
   0  pick_up_the_black_bowl          trials=50  max_steps=220   pick up the black bowl
   1  HolodeckCloseLaptop_scene117     trials=20  max_steps=1099  close the laptop lid in front of you
   2  push_T                           trials=25  max_steps=600   Push the T-shaped block.
"""


def test_parse_tasks():
    got = catalog.parse_tasks(TASKS_TEXT + "garbage line\n")
    assert [t["id"] for t in got] == [0, 1, 2]
    assert got[1] == {"id": 1, "name": "HolodeckCloseLaptop_scene117",
                      "instruction": "close the laptop lid in front of you", "trials": 20,
                      "max_steps": 1099}


def test_parse_describe_tolerates_nulls_and_checks_schema(tmp_path):
    py = tmp_path / "python"
    py.write_text("")
    d = {"schema": 1, "suite": "libero",
         "robot": {"name": None, "kind": "arm", "dofs": None, "end_effectors": None,
                   "cameras": [{"name": "agentview"}, "wrist", 3]},
         "simulator": None,
         "tasks": [{"id": 0, "name": None, "instruction": None, "assets": True}, {"id": "x"},
                   None, {"id": 2, "trials": 7, "assets": "yes"}],
         "trials": {"0": 4},
         "ready": {"ok": True, "reason": None, "env": "hibench-libero", "python": str(py)},
         "one_episode": ["--tasks", "{task}"],
         "variants": {"option": "suite", "values": ["a", "b;rm"], "default": "zz"}}
    got = catalog.parse_describe(d, "libero")
    assert got["robot"] == {"name": None, "kind": "arm", "dofs": None, "end_effectors": [],
                            "cameras": ["agentview", "wrist"], "action_modes": []}
    assert [(t["id"], t["trials"]) for t in got["tasks"]] == [(0, 4), (2, 7)]
    assert [t["assets"] for t in got["tasks"]] == [True, None]   # not a bool: not checked
    assert got["ready"] is True and got["python"] == str(py) and got["env"] == "hibench-libero"
    # A bad value is dropped and the default falls back to the first one left.
    # No changes_tasks: assume the tasks change (reload them).
    assert got["variants"] == {"option": "suite", "values": ["a"], "default": "a",
                               "current": "a", "changes_tasks": True}
    # --all: the suite out of the list; a python that is not a file is not used.
    d2 = {"schema": 1, "suites": [{**d, "suite": "robodojo", "ready": {"python": "/nope"}}]}
    r = catalog.parse_describe(d2, "robodojo")
    assert r["python"] is None and r["ready"] is False
    assert catalog.parse_describe(d2, "libero") is None
    # Another schema, or not an object: not read (the static fallback is used).
    assert catalog.parse_describe({**d, "schema": 2}, "libero") is None
    assert catalog.parse_describe([d], "libero") is None
    assert catalog.parse_describe({"schema": 1, "ready": None, "robot": None, "tasks": None},
                                  "libero")["tasks"] == []


def test_episode_args():
    assert catalog.episode_args(None, 3, 0) == ["--tasks", "3", "--trials", "1"]
    assert catalog.episode_args(None, 3, 2) is None
    one = ["--tasks", "{task}", "--trials", "1", "-o", "first_trial={trial}"]
    assert catalog.episode_args(one, 3, 2) == ["--tasks", "3", "--trials", "1", "-o",
                                               "first_trial=2"]
    assert catalog.episode_args(["--tasks", "{task}"], 3, 1) is None
    assert catalog.canonical("RoboJudo") == "robodojo" and catalog.canonical("reach") is None


def _client(fake):
    lc = benchrun.Launcher(fake / "results", live_dir=None)
    return TestClient(create_app(launcher=lc)), lc


def _wait_ended(lc, timeout=10.0):
    """Stop the run (the fake waits for the agent panel) and wait until it has ended."""
    end = time.time() + timeout
    while time.time() < end and not lc.status()["log"]:
        time.sleep(0.05)
    if lc.status()["run"]["state"] == "running":
        lc.stop(wait_s=1.0)
    while time.time() < end:
        if lc.status()["run"]["state"] == "ended":
            return
        time.sleep(0.05)
    raise AssertionError(lc.status())


def test_cards_static_fallback(fake, monkeypatch):
    monkeypatch.setenv("FAKE_HIBENCH_LIBERO_READY", "1")
    c, _ = _client(fake)
    info = c.get("/api/bench/catalog").json()
    assert info["available"]
    by = {s["suite"]: s for s in info["suites"]}
    assert list(by) == ["libero", "robodojo", "locomanilab"]
    assert by["libero"]["ready"] and by["libero"]["source"] == "static"
    assert by["libero"]["robot"]["name"] == "libero-panda" and by["libero"]["n_tasks"] == 3
    assert "python" not in by["libero"] and "tasks" not in by["libero"]
    # A required step not done is the reason; the smoke test --check skips is not.
    assert not by["robodojo"]["ready"] and by["robodojo"]["why"] == \
        "robodojo-root: a step for you to do"
    assert not by["locomanilab"]["ready"] and "no setup check" in by["locomanilab"]["why"]
    d = c.get("/api/bench/catalog/libero").json()
    assert [t["name"] for t in d["tasks"]] == ["libero_a0", "libero_a1", "libero_a2"]
    d = c.get("/api/bench/catalog/libero?variant=libero_10").json()
    assert d["tasks"][0]["name"] == "libero_b0"
    assert c.get("/api/bench/catalog/libero?variant=nope").status_code == 400
    assert c.get("/api/bench/catalog/robojudo").json()["suite"] == "robodojo"
    assert c.get("/api/bench/catalog/reach").status_code == 404


def test_start_one_episode_static(fake, monkeypatch):
    monkeypatch.setenv("FAKE_HIBENCH_LIBERO_READY", "1")
    c, lc = _client(fake)
    r = c.post("/api/bench/catalog/start",
               json={"suite": "libero", "task": 2, "variant": "libero_10"})
    assert r.status_code == 200, r.text
    _wait_ended(lc)
    argv = json.loads((fake / "argv.json").read_text())["argv"]
    assert argv[:3] == ["libero", "--policy", catalog.agent_policy()]
    assert argv[argv.index("--option") + 1] == "suite=libero_10"
    i = argv.index("--tasks")
    assert argv[i:i + 4] == ["--tasks", "2", "--trials", "1"]
    # Trial 0 only without describe; a task it does not have; a suite that is not ready.
    assert c.post("/api/bench/catalog/start",
                  json={"suite": "libero", "task": 0, "trial": 1}).status_code == 400
    assert c.post("/api/bench/catalog/start",
                  json={"suite": "libero", "task": 9}).status_code == 400
    r = c.post("/api/bench/catalog/start", json={"suite": "robodojo", "task": 0})
    assert r.status_code == 409 and r.json()["code"] == "bench_not_ready"
    assert c.post("/api/bench/catalog/start",
                  json={"suite": "reach", "task": 0}).status_code == 400


def test_start_with_describe(fake, monkeypatch):
    monkeypatch.setenv("FAKE_HIBENCH_DESCRIBE", "1")
    c, lc = _client(fake)
    by = {s["suite"]: s for s in c.get("/api/bench/catalog").json()["suites"]}
    lib = by["libero"]
    assert lib["source"] == "describe" and lib["ready"] and lib["trial_pick"]
    assert lib["robot"] == {"name": "libero-bot", "kind": "arm", "dofs": None,
                            "end_effectors": [], "cameras": ["front"], "action_modes": []}
    assert not by["robodojo"]["ready"] and by["robodojo"]["why"] == "manual step robodojo-root"
    d = c.get("/api/bench/catalog/libero").json()
    assert [(t["id"], t["trials"]) for t in d["tasks"]] == [(0, 3), (1, 5)]
    assert c.post("/api/bench/catalog/start",
                  json={"suite": "libero", "task": 1, "trial": 5}).status_code == 400
    r = c.post("/api/bench/catalog/start", json={"suite": "libero", "task": 1, "trial": 4})
    assert r.status_code == 200, r.text
    _wait_ended(lc)
    argv = json.loads((fake / "argv.json").read_text())["argv"]
    i = argv.index("--tasks")
    assert argv[i:i + 6] == ["--tasks", "1", "--trials", "1", "-o", "first_trial=4"]


def test_start_refuses_a_task_whose_assets_are_missing(fake, monkeypatch):
    monkeypatch.setenv("FAKE_HIBENCH_DESCRIBE", "1")
    monkeypatch.setenv("FAKE_HIBENCH_ASSETS", "1")
    c, lc = _client(fake)
    d = c.get("/api/bench/catalog/libero").json()
    assert [(t["id"], t["assets"]) for t in d["tasks"]] == [(0, None), (1, None), (2, False)]
    r = c.post("/api/bench/catalog/start", json={"suite": "libero", "task": 2})
    assert r.status_code == 409 and r.json()["code"] == "bench_task_assets", r.text
    assert c.post("/api/bench/catalog/start",
                  json={"suite": "libero", "task": 0}).status_code == 200
    _wait_ended(lc)


def test_start_with_describe_on_the_agent_track(fake, monkeypatch):
    """A hibench with tracks: the tasks carry the agent budgets, and the run gets
    ``--track agent`` once (from one_episode) and hiUI's speeds as policy options."""
    monkeypatch.setenv("FAKE_HIBENCH_DESCRIBE", "1")
    monkeypatch.setenv("FAKE_HIBENCH_TRACKS", "1")
    c, lc = _client(fake)
    d = c.get("/api/bench/catalog/libero").json()
    assert d["track"] == "agent" and d["step_factor"] == 3
    assert [t["max_steps"] for t in d["tasks"]] == [660, 660]
    r = c.post("/api/bench/catalog/start", json={"suite": "libero", "task": 1, "trial": 2})
    assert r.status_code == 200, r.text
    assert lc.agent_link()["track"] == "agent"
    _wait_ended(lc)
    argv = json.loads((fake / "argv.json").read_text())["argv"]
    assert argv.count("--track") == 1 and argv[argv.index("--track") + 1] == "agent"
    po = [argv[i + 1] for i, a in enumerate(argv) if a == "--policy-option"]
    assert po == [f"ee_speed={catalog.EE_SPEED}", f"gripper_s={catalog.GRIPPER_S}"]


def test_start_with_describe_without_tracks_is_on_the_standard_budget(fake, monkeypatch):
    """An older hibench refuses describe --track: asked once, then the standard budgets and
    no --track in the run."""
    monkeypatch.setenv("FAKE_HIBENCH_DESCRIBE", "1")
    c, lc = _client(fake)
    d = c.get("/api/bench/catalog/libero").json()
    assert d["track"] == "standard" and d["step_factor"] == 1 and d["source"] == "describe"
    c.get("/api/bench/catalog/robodojo")
    calls = (fake / "describe_calls.txt").read_text().splitlines()
    assert sum("--track" in x for x in calls) == 1   # not asked again for the next suite
    r = c.post("/api/bench/catalog/start", json={"suite": "libero", "task": 0})
    assert r.status_code == 200, r.text
    assert lc.agent_link()["track"] == "standard"
    _wait_ended(lc)
    argv = json.loads((fake / "argv.json").read_text())["argv"]
    assert "--track" not in argv and "--policy-option" in argv


def test_agent_track_once_even_without_it_in_one_episode(fake, monkeypatch):
    """A describe on the agent track whose one_episode lacks --track still runs on it."""
    d = {"schema": 1, "suite": "libero", "track": "agent",
         "tracks": {"standard": {"step_factor": 1}, "agent": {"step_factor": 3}},
         "tasks": [{"id": 0, "max_steps": 660}], "one_episode": ["--tasks", "{task}"]}
    got = catalog.parse_describe(d, "libero")
    assert got["track"] == "agent" and got["step_factor"] == 3
    # A track it does not list, or no tracks at all: the standard budget.
    assert catalog.parse_describe({**d, "tracks": {}}, "libero")["track"] == "standard"
    assert catalog.parse_describe({**d, "track": "other"}, "libero")["track"] == "standard"


@pytest.mark.parametrize("bad", [{"suite": "libero", "task": "0; rm"},
                                 {"suite": "libero", "task": 0, "variant": "x y"}])
def test_start_rejects_bad_fields(fake, monkeypatch, bad):
    monkeypatch.setenv("FAKE_HIBENCH_LIBERO_READY", "1")
    c, _ = _client(fake)
    assert c.post("/api/bench/catalog/start", json=bad).status_code in (400, 422)


# ---------------------------------------------------------------- real describe output
# tests/data/describe_*.json: `hibench describe <suite> --json` at hiBench ebc67e1.
DATA = Path(__file__).parent / "data"


def _real(suite):
    return json.loads((DATA / f"describe_{suite}.json").read_text())


def test_real_describe_libero():
    d = catalog.parse_describe(_real("libero"), "libero")
    assert d["robot"]["name"] == "libero-panda" and d["robot"]["dofs"] == 7
    assert d["robot"]["end_effectors"] == ["eef"]
    assert d["robot"]["action_modes"] == ["cartesian_delta", "cartesian"]
    assert len(d["tasks"]) == 10 and {t["trials"] for t in d["tasks"]} == {50}
    v = d["variants"]
    assert v["option"] == "suite" and v["changes_tasks"] is True
    assert v["default"] == "libero_spatial" and "libero_10" in v["values"]
    assert d["env"] == "hibench-libero" and d["why"] == ""
    assert catalog.panel_note(d["robot"]["action_modes"]) == ""
    assert catalog.episode_args(d["one_episode"], 2, 3) == [
        "--tasks", "2", "--trials", "1", "--first-trial", "3"]


def test_real_describe_robodojo_per_task_trials():
    raw = _real("robodojo")
    d = catalog.parse_describe(raw, "robodojo")
    # Top-level trials is only the smallest; each task keeps its own (25 or 50).
    assert raw["suites"][0]["trials"] == 25
    by = {t["id"]: t["trials"] for t in d["tasks"]}
    assert len(by) == 54 and set(by.values()) == {25, 50}
    assert by == {t["id"]: t["trials"] for t in raw["suites"][0]["tasks"]}
    assert d["ready"] is False and d["why"].startswith("robodojo-root: export ROBODOJO_ROOT=")
    assert d["robot"]["end_effectors"] == ["left", "right"]
    assert d["variants"] is None


def test_real_describe_locomanilab():
    raw = _real("locomanilab")
    d = catalog.parse_describe(raw, "locomanilab")
    by = {t["id"]: t["trials"] for t in d["tasks"]}
    assert len(by) == 234 and set(by.values()) == {10, 20} and by[0] == 20
    assert raw["suites"][0]["trials"] == 10
    assert d["ready"] is False and "LOCOMANILAB_ROOT" in d["why"]
    assert "humanoid_benchmark" not in d["why"]
    v = d["variants"]
    assert v["option"] == "wbc" and v["changes_tasks"] is False and v["default"] == "sonic"
    assert d["robot"]["action_modes"] == ["motion_latent"]
    assert catalog.panel_note(["motion_latent"]) == "agent.bench_note.latent"
    assert catalog.panel_note(["motion_clip"]) == "agent.bench_note.latent"
    assert catalog.panel_note(["base_velocity", "position"]) == ""


def _real_client(fake, monkeypatch):
    monkeypatch.setenv("FAKE_HIBENCH_DESCRIBE", "1")
    monkeypatch.setenv("FAKE_HIBENCH_DESCRIBE_DATA", str(DATA))
    return _client(fake)


def test_cards_from_real_describe(fake, monkeypatch):
    c, _ = _real_client(fake, monkeypatch)
    by = {s["suite"]: s for s in c.get("/api/bench/catalog").json()["suites"]}
    assert all(s["source"] == "describe" for s in by.values())
    assert by["libero"]["ready"] and by["libero"]["trial_pick"]
    assert by["robodojo"]["why"].startswith("robodojo-root: export ROBODOJO_ROOT=")
    assert "LOCOMANILAB_ROOT" in by["locomanilab"]["why"]
    # wbc: sonic and heft give the panel nothing to press; the dialog starts on amo.
    v = by["locomanilab"]["variants"]
    assert v["pick"] == "amo"
    assert v["info"]["sonic"]["panel_note"] == "agent.bench_note.latent"
    assert v["info"]["heft"]["panel_note"] == "agent.bench_note.latent"
    assert v["info"]["amo"] == {"action_modes": ["base_velocity", "position"], "panel_note": ""}
    # libero's suite changes the tasks: no per-variant robot lookup, pick is the default.
    assert by["libero"]["variants"]["pick"] == "libero_spatial"
    assert "info" not in by["libero"]["variants"]


def test_cards_with_describe_skip_the_setup_check_of_every_suite(fake, monkeypatch):
    # describe says whether a suite is ready and which python runs it: the setup check of
    # all 23 suites (about 40 s) is not run for the tab's three.
    calls = []
    real = benchrun.read_suites
    monkeypatch.setattr(benchrun, "read_suites", lambda h: calls.append(h) or real(h))
    c, _ = _real_client(fake, monkeypatch)
    info = c.get("/api/bench/catalog").json()
    assert info["available"] and len(info["suites"]) == 3
    assert calls == []


def test_variant_robots_in_one_describe_call(fake, monkeypatch):
    # hiBench 4d5f428: variants.robots gives every wbc's robot, so locomanilab is read with
    # one describe call, not one more per other variant.
    monkeypatch.setenv("FAKE_HIBENCH_VARIANT_ROBOTS", "1")
    monkeypatch.setenv("FAKE_HIBENCH_TRACKS", "1")   # else each call is asked again without --track
    calls = []
    real = catalog._run_text
    monkeypatch.setattr(catalog, "_run_text", lambda argv, t: calls.append(argv) or real(argv, t))
    c, _ = _real_client(fake, monkeypatch)
    d = c.get("/api/bench/catalog/locomanilab").json()
    v = d["variants"]
    assert v["pick"] == "amo"
    assert v["info"]["heft"]["panel_note"] == "agent.bench_note.latent"
    assert v["info"]["amo"] == {"action_modes": ["base_velocity", "position"], "panel_note": ""}
    described = [a for a in calls if "describe" in a and "locomanilab" in a]
    assert len(described) == 1 and "-o" not in described[0]


def test_variant_robots_tolerates_a_missing_robot():
    v = {"robots": {"a": {"action_modes": ["position", "bad mode;"]}, "b": None}}
    assert catalog._variant_modes(v, ["a", "b"]) is None
    assert catalog._variant_modes(v, ["a"]) == {"a": ["position"]}
    assert catalog._variant_modes({}, ["a"]) is None


def test_start_real_describe_trial_limits(fake, monkeypatch):
    monkeypatch.setenv("FAKE_HIBENCH_ALL_READY", "1")
    c, lc = _real_client(fake, monkeypatch)
    rd = c.get("/api/bench/catalog/robodojo").json()
    small = next(t["id"] for t in rd["tasks"] if t["trials"] == 25)
    big = next(t["id"] for t in rd["tasks"] if t["trials"] == 50)
    # A 25-trial task stops at 24; a 50-trial task goes past the top-level 25.
    assert c.post("/api/bench/catalog/start",
                  json={"suite": "robodojo", "task": small, "trial": 25}).status_code == 400
    r = c.post("/api/bench/catalog/start", json={"suite": "robodojo", "task": big, "trial": 40})
    assert r.status_code == 200, r.text
    _wait_ended(lc)
    argv = json.loads((fake / "argv.json").read_text())["argv"]
    i = argv.index("--tasks")
    assert argv[i:i + 6] == ["--tasks", str(big), "--trials", "1", "--first-trial", "40"]


def test_start_real_describe_libero_variant(fake, monkeypatch):
    c, lc = _real_client(fake, monkeypatch)
    r = c.post("/api/bench/catalog/start",
               json={"suite": "libero", "task": 2, "trial": 3, "variant": "libero_10"})
    assert r.status_code == 200, r.text
    _wait_ended(lc)
    argv = json.loads((fake / "argv.json").read_text())["argv"]
    assert argv[argv.index("--option") + 1] == "suite=libero_10"
    i = argv.index("--tasks")
    assert argv[i:i + 6] == ["--tasks", "2", "--trials", "1", "--first-trial", "3"]


@pytest.mark.parametrize("has_option", [True, False])
def test_robodojo_agent_episode_asks_for_cartesian(fake, monkeypatch, has_option):
    """RoboDojo's agent episodes run with ``-o cartesian=true`` when describe with it reports
    cartesian (the panel's arm buttons); a hibench without the option: described and run as
    before, no option in the run."""
    monkeypatch.setenv("FAKE_HIBENCH_ALL_READY", "1")
    if has_option:
        monkeypatch.setenv("FAKE_HIBENCH_CARTESIAN", "1")
    c, lc = _real_client(fake, monkeypatch)
    rd = c.get("/api/bench/catalog/robodojo").json()
    modes = rd["robot"]["action_modes"]
    assert ("cartesian" in modes) == has_option
    assert rd["agent_options"] == ({"cartesian": "true"} if has_option else {})
    task = next(t["id"] for t in rd["tasks"] if t["assets"] is not False)
    r = c.post("/api/bench/catalog/start", json={"suite": "robodojo", "task": task})
    assert r.status_code == 200, r.text
    _wait_ended(lc)
    argv = json.loads((fake / "argv.json").read_text())["argv"]
    opts = [argv[i + 1] for i, a in enumerate(argv) if a == "--option"]
    assert opts == (["cartesian=true"] if has_option else [])
    lib = c.get("/api/bench/catalog/libero").json()   # other suites: no agent options
    assert lib["agent_options"] == {}
