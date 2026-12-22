"""Force and tactile readings for the page (hiui.robot.force): a robot connected here, and a hiBench
run's live monitor (fake, in hiRobot docs/live.md's format), both in the monitor's shape."""

import json
import math
import time
from pathlib import Path

import numpy as np
import pytest

from hiui.bench import live as benchlive
from hiui.robot import force
from fake_monitor import FakeMonitor

WEB = Path(__file__).resolve().parents[1] / "src" / "hiui" / "web"

UR_WRENCH = {"name": "tcp_force", "kind": "wrench", "link": "wrist_3_link", "reference": "base",
             "shape": [6], "units": "N", "force_range": [-50, 50]}
DEX3 = {"name": "left_hand_pressure", "kind": "tactile", "shape": [9, 12], "units": "raw"}
PADS = {"name": "palm", "kind": "tactile", "shape": [2, 4], "units": "N",
        "layout": [{"name": "a", "index": [0, 0, 4], "grid": [2, 2], "at": [0.3, 0.5]},
                   {"name": "b", "index": [1, 0, 4], "grid": [1, 4], "at": [0.7, 0.5]}]}
INSPIRE = {"name": "right_force", "kind": "tactile", "shape": [6], "units": "raw",
           "labels": ["pinky", "ring", "middle", "index", "thumb_bend", "thumb_rotation"]}


class Obs:
    def __init__(self, wrench=None, tactile=None):
        self.wrench, self.tactile = wrench or {}, tactile or {}


# --------------------------------------------------------------- declarations


def test_declarations_keep_what_the_page_draws():
    out = force.clean_sensors([UR_WRENCH, DEX3, PADS, dict(PADS, name="palm_r", layout=None,
                                                         mirror_of="palm"), INSPIRE])
    assert [s["name"] for s in out] == ["tcp_force", "left_hand_pressure", "palm", "palm_r",
                                        "right_force"]
    w = out[0]
    assert w["reference"] == "base" and w["force_range"] == [-50, 50] and "link" not in w
    assert out[1]["shape"] == [9, 12] and out[1]["units"] == "raw" and "layout" not in out[1]
    assert [r["name"] for r in out[2]["layout"]] == ["a", "b"]
    assert out[3]["mirror_of"] == "palm" and "layout" not in out[3]
    assert out[4]["labels"][0] == "pinky"


def test_bad_declarations_are_left_out():
    bad = [None, 3, {"name": "", "kind": "wrench"}, {"name": "x", "kind": "pressure"},
           dict(DEX3), dict(DEX3)]   # the second one of a name
    pads = dict(PADS, layout=[{"name": "a", "index": [0, 0, 4], "grid": [3, 3]},   # 9 != 4
                              {"name": "b", "index": [1, 0, 4], "grid": [2, 2]}])
    out = force.clean_sensors(bad + [pads, dict(INSPIRE, range=[5, 1], shape=[0])])
    assert [s["name"] for s in out] == ["left_hand_pressure", "palm", "right_force"]
    assert [r["name"] for r in out[1]["layout"]] == ["b"]
    assert "range" not in out[2] and out[2]["shape"] == []   # lo >= hi, a zero dimension
    assert force.clean_sensors("nope") == []


def test_declare_reads_hirobot_force_sensors():
    from hirobot.core.embodiment import ForceSensor

    sensors = [ForceSensor(**UR_WRENCH), ForceSensor(**PADS)]
    out = force.declare(sensors)
    assert out[0]["name"] == "tcp_force" and out[0]["reference"] == "base"
    assert out[1]["layout"][1] == {"name": "b", "index": [1, 0, 4], "grid": [1, 4],
                                   "at": [0.7, 0.5]}


# --------------------------------------------------------------- readings


def test_readings_nan_is_null_and_rounding_follows_units():
    sensors = force.clean_sensors([UR_WRENCH, DEX3, PADS])
    dex = np.zeros((9, 12), dtype=np.float32)
    dex[0, 0], dex[8, 11], dex[4, 4] = 12.6, np.nan, 300.2
    pads = np.array([[1.234, 2, 3, np.nan], [np.nan] * 4], dtype=np.float32)
    out = force.readings(Obs({"tcp_force": [1.0, np.nan, -19.6, 0, np.inf, 0.5]},
                             {"left_hand_pressure": dex, "palm": pads}), sensors)
    assert out["wrench"]["tcp_force"] == [1.0, None, pytest.approx(-19.6), 0.0, None, 0.5]
    t = out["tactile"]
    assert t["left_hand_pressure"] == {"sum": 313, "max": 300}   # raw: ints, NaN skipped
    assert t["palm"]["sum"] == pytest.approx(6.23) and t["palm"]["max"] == 3.0
    assert t["palm"]["regions"] == {"a": {"sum": pytest.approx(6.23), "max": 3.0},
                                    "b": {"sum": None, "max": None}}   # a pad with no number
    full = out["tactile_full"]["left_hand_pressure"]
    assert full["shape"] == [9, 12] and len(full["data"]) == 108
    assert full["data"][0] == 13 and full["data"][-1] is None
    assert out["tactile_full"]["palm"]["data"][:4] == [1.23, 2.0, 3.0, None]
    json.dumps(out, allow_nan=False)   # plain JSON


def test_a_huge_array_gives_only_its_summary(monkeypatch):
    monkeypatch.setattr(force, "MAX_CELLS", 10)
    out = force.readings(Obs(tactile={"big": np.ones((4, 4))}), [])
    assert out["tactile"]["big"] == {"sum": 16.0, "max": 1.0} and out["tactile_full"] == {}


def test_robot_without_force_gives_empty_maps():
    assert force.readings(Obs(), []) == {"wrench": {}, "tactile": {}, "tactile_full": {}}


# --------------------------------------------------------------- a connected robot


BODY = """\
device: body
control_hz: 100
floating_base: false
joints: [{name: j}]
force_sensors:
  - {name: wrist, kind: wrench, link: tool, force_range: [-50, 50]}
  - name: pad
    kind: tactile
    units: N
    labels: [centre, corner]
    sim:
      - {link: pad, pos: [0, 0, 0.01], radius: 0.08}
      - {link: pad, pos: [0.09, 0.09, 0.01], radius: 0.005}
"""


def test_session_describe_and_snapshot_carry_force(tmp_path):
    """A toy robot whose observations carry a wrench and a tactile array, through Session."""
    from hirobot import make_robot

    from hiui.robot.session import Session

    (tmp_path / "arm.yaml").write_text(BODY)

    def factory(config, mode, overrides):
        robot = make_robot(str(tmp_path / "arm.yaml"))
        inner = robot.get_observation

        def observe():
            obs = inner()
            obs.wrench = {"wrist": np.array([0.0, 0.0, -19.6, 0.1, np.nan, 0.0])}
            obs.tactile = {"pad": np.array([9.81, np.nan], dtype=np.float32)}
            return obs
        robot.get_observation = observe
        return robot

    s = Session(str(tmp_path / "arm.yaml"), "sim", None, robot_factory=factory)
    s.start()
    try:
        d = s.describe()
        assert [(f["name"], f["kind"]) for f in d["force_sensors"]] == [("wrist", "wrench"),
                                                                        ("pad", "tactile")]
        assert d["force_sensors"][1]["labels"] == ["centre", "corner"]
        end = time.time() + 5
        while time.time() < end and not s.snapshot().get("wrench"):
            time.sleep(0.02)
        snap = s.snapshot()
        assert snap["wrench"]["wrist"][2] == pytest.approx(-19.6) and snap["wrench"]["wrist"][4] is None
        assert snap["tactile"]["pad"] == {"sum": 9.81, "max": 9.81}
        assert snap["tactile_full"]["pad"] == {"shape": [2], "data": [9.81, None]}
        json.dumps(snap, allow_nan=False)
    finally:
        s.close()


def test_mujoco_sim_wrench_reaches_the_snapshot():
    """ur_ur5e_mujoco: a real MuJoCo wrench (tcp_force, base frame)."""
    pytest.importorskip("mujoco")
    from hiui.robot.session import Session

    try:
        s = Session("ur_ur5e_mujoco", "sim", None)
    except Exception as e:  # noqa: BLE001 - no MuJoCo model on this machine
        pytest.skip(f"ur_ur5e_mujoco: {e}")
    if s.sim_backend != "mujoco":
        s.close()
        pytest.skip("not the MuJoCo backend")
    s.start()
    try:
        assert s.describe()["force_sensors"][0]["name"] == "tcp_force"
        end = time.time() + 10
        while time.time() < end and not s.snapshot().get("wrench"):
            time.sleep(0.05)
        w = s.snapshot()["wrench"]["tcp_force"]
        assert len(w) == 6 and all(v is None or math.isfinite(v) for v in w)
    finally:
        s.close()


# --------------------------------------------------------------- a hiBench run


@pytest.fixture
def sock(tmp_path):
    return str(tmp_path / "m.sock")


def _until(fn, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.02)
    raise AssertionError("timed out")


def test_bench_monitor_force_fields(sock):
    mon = FakeMonitor(sock, force_sensors=[UR_WRENCH, PADS, {"name": "?", "kind": "x"}],
                      tactile_full=True)
    c = benchlive.Client(sock).start()
    try:
        hello = _until(lambda: c.snapshot()["hello"])
        assert [s["name"] for s in hello["force_sensors"]] == ["tcp_force", "palm"]
        assert hello["tactile_full"] is True
        mon.send("state", robot="arm", step=1, wrench={"tcp_force": [0, 0, -19.6, 0, None, 0],
                                                       "short": [1, 2]},
                 tactile={"palm": {"sum": 6.2, "max": 3, "regions": {"a": {"sum": 6.2, "max": 3},
                                                                    "b": {"sum": None, "max": None}}}},
                 tactile_full={"palm": {"shape": [2, 4], "data": [1, 2, 3, None, None, None, None, None]},
                               "bad": {"shape": [3], "data": [1, 2]}})
        st = _until(lambda: (c.snapshot()["state"] or {}).get("wrench") and c.snapshot()["state"])
        assert st["wrench"] == {"tcp_force": [0.0, 0.0, -19.6, 0.0, None, 0.0]}   # "short": dropped
        assert st["tactile"]["palm"]["regions"]["b"] == {"sum": None, "max": None}
        assert list(st["tactile_full"]) == ["palm"]   # shape and data disagree: dropped
        # A later state with no tactile_full (they come at most 5 times a second) keeps the last.
        mon.send("state", robot="arm", step=2, wrench={"tcp_force": [1, 0, 0, 0, 0, 0]},
                 tactile={"palm": {"sum": 1, "max": 1}})
        st = _until(lambda: c.snapshot()["state"]["step"] == 2 and c.snapshot()["state"])
        assert st["wrench"]["tcp_force"][0] == 1.0
        assert st["tactile_full"]["palm"]["shape"] == [2, 4]
    finally:
        c.close()
        mon.close()


def test_bench_monitor_without_force(sock):
    mon = FakeMonitor(sock)
    c = benchlive.Client(sock).start()
    try:
        hello = _until(lambda: c.snapshot()["hello"])
        assert hello["force_sensors"] == [] and hello["tactile_full"] is False
        mon.send("state", robot="arm", step=1)
        st = _until(lambda: c.snapshot()["state"])
        assert "wrench" not in st and "tactile_full" not in st
    finally:
        c.close()
        mon.close()


# --------------------------------------------------------------- the page


def test_page_loads_force_view_before_app():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert html.index('src="/static/force.js"') < html.index('src="/static/app.js"')
    js = (WEB / "force.js").read_text(encoding="utf-8")
    assert "window.HiForce" in js and "localStorage" in js
    app = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'keys.includes("force")' in app and "agentBenchForce" in app
    # The force tile's key comes from the panel registry (web/panels.js).
    panels = (WEB / "panels.js").read_text(encoding="utf-8")
    assert '(ctx.force.length ? ["force"] : [])' in panels


def test_force_view_keys_exist():
    """Keys force.js and app.js build at run time (force.kind_<kind>, w_<mode>, t_<mode>)."""
    import re

    src = (WEB / "i18n.js").read_text(encoding="utf-8")
    js = (WEB / "force.js").read_text(encoding="utf-8")
    keys = set(re.findall(r'\bt\(\s*"(force\.[\w.]+)"', js))
    keys |= {f"force.kind_{k}" for k in ("wrench", "tactile")}
    keys |= {f"force.w_{k}" for k in ("arrows", "plot", "numbers")}
    keys |= {f"force.t_{k}" for k in ("grid", "summary")}
    for lang in ("zh", "en"):
        block = src.split(f"  {lang}: {{", 1)[1].split("\n  },", 1)[0]
        missing = [k for k in keys if f'"{k}":' not in block]
        assert missing == [], (lang, missing)
