"""Monitoring: the alert rules on plain dicts, and /api/status on the toy and MuJoCo bodies."""

import json
import os
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from hiui import cli
from hiui.robot import monitor
from hiui.robot import session as session_mod
from hiui.server import create_app
from hiui.robot.session import EMPTY_STATUS, Session

STATUS_KEYS = {"t", "battery", "max_joint_temperature", "joint_temperature", "board_temperature",
               "joint_faults", "fault", "audit", "safety", "command", "extra", "skill_running",
               "sources", "limits", "alerts"}

#: key prefix -> section, one entry per alert kind.
SECTIONS = {"loop_error": "link", "loop_hz": "link", "obs_age": "link", "stale": "link",
            "stopped": "link", "battery": "health", "temp": "health", "joint_fault": "health",
            "fault": "safety", "estop": "safety", "preempted": "safety", "refused": "safety",
            "sim_check": "safety", "sim_check_row": "safety"}


def _wait(pred, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


def _keys(alerts):
    return {a["key"]: a for a in alerts}


def _check_shape(alerts):
    for a in alerts:
        assert set(a) == {"level", "key", "section", "text", "args"}
        assert isinstance(a["args"], dict)
        assert a["level"] in ("red", "yellow")
        assert a["section"] == SECTIONS[a["key"].split(":")[0]], a
        assert isinstance(a["text"], str) and a["text"]


# ------------------------------------------------------------------ link rules

@pytest.mark.parametrize("loop_hz, level", [
    (50.0, None), (40.0, None), (39.9, "yellow"), (25.0, "yellow"), (24.9, "red"), (0.0, "red"),
])
def test_loop_hz_boundaries(loop_hz, level):
    out = _keys(monitor.alerts({"control_hz": 50.0, "loop_hz": loop_hz}, {}))
    if level is None:
        assert "loop_hz" not in out
    else:
        assert out["loop_hz"]["level"] == level
        assert out["loop_hz"]["text"] == f"Control loop {loop_hz:.1f} Hz (expected 50 Hz)"
        assert out["loop_hz"]["args"] == {"hz": f"{loop_hz:.1f}", "target": "50"}


def test_loop_hz_not_checked_in_the_grace_period():
    snap = {"control_hz": 50.0, "loop_hz": 1.0}
    assert monitor.alerts(snap, {}, check_loop_hz=False) == []
    assert monitor.LOOP_HZ_GRACE_S == 2.0


@pytest.mark.parametrize("age, level", [
    (0.05, None), (0.1, None), (0.11, "yellow"), (1.0, "yellow"), (1.01, "red"), (5.0, "red"),
])
def test_obs_age_boundaries(age, level):
    # 5 periods at 50 Hz is 0.1 s; 1 s is red whatever the rate.
    out = _keys(monitor.alerts({"control_hz": 50.0, "loop_hz": 50.0, "obs_age": age}, {}))
    if level is None:
        assert "obs_age" not in out
    else:
        assert out["obs_age"]["level"] == level


def test_obs_age_text_and_no_rate():
    out = _keys(monitor.alerts({"control_hz": 50.0, "obs_age": 1.4}, {}))
    assert out["obs_age"]["text"] == "No observation for 1.4 s"
    assert out["obs_age"]["args"] == {"age": "1.4 s"}
    out = _keys(monitor.alerts({"control_hz": 50.0, "obs_age": 0.25}, {}))
    assert out["obs_age"]["text"] == "No observation for 250 ms"
    assert out["obs_age"]["args"] == {"age": "250 ms"}
    # Without control_hz only the 1 s red rule applies.
    assert monitor.alerts({"obs_age": 0.5}, {}) == []
    assert _keys(monitor.alerts({"obs_age": 1.5}, {}))["obs_age"]["level"] == "red"


def test_stale_source():
    lim = {"body": 0.06, "head": 0.1}
    snap = {"sources": {"body": {"age": 0.06, "seq": 1}, "head": {"age": 0.12, "seq": 1},
                        "wrist": {"age": 9.0, "seq": 1},       # no limit: never stale
                        "left_hand": {"age": None, "seq": 1}}}  # unknown age
    out = _keys(monitor.alerts(snap, {}, limits=lim))
    assert set(out) == {"stale:head"}
    assert out["stale:head"]["level"] == "yellow"
    assert out["stale:head"]["text"] == "Source head delayed 120 ms"
    assert out["stale:head"]["args"] == {"source": "head", "age": "120 ms"}
    snap["sources"]["body"]["age"] = 0.061
    assert "stale:body" in _keys(monitor.alerts(snap, {}, limits=lim))


def test_stopped_source():
    out = _keys(monitor.alerts({}, {}, unchanged={"body": 0.5, "head": 1.0, "cam": 2.3,
                                                  "x": None}))
    assert set(out) == {"stopped:cam"}
    assert out["stopped:cam"]["level"] == "red"
    assert out["stopped:cam"]["text"] == "Source cam stopped for 2.3 s"
    assert out["stopped:cam"]["args"] == {"source": "cam", "age": "2.3 s"}
    assert "stopped:head" in _keys(monitor.alerts({}, {}, unchanged={"head": 1.01}))


def test_loop_error():
    out = _keys(monitor.alerts({"error": "RuntimeError: boom"}, {}))
    assert out["loop_error"]["level"] == "red"
    assert out["loop_error"]["text"] == "Control loop error: RuntimeError: boom"
    assert out["loop_error"]["args"] == {"error": "RuntimeError: boom"}
    assert monitor.alerts({"error": ""}, {}) == []


# ------------------------------------------------------------------ health rules

@pytest.mark.parametrize("soc, level", [
    (50.0, None), (20.0, None), (19.9, "yellow"), (10.0, "yellow"), (9.9, "red"), (0, "red"),
])
def test_battery_boundaries(soc, level):
    out = _keys(monitor.alerts({}, {"battery": {"soc": soc}}))
    if level is None:
        assert "battery" not in out
    else:
        assert out["battery"]["level"] == level


def test_battery_text_and_unreported():
    battery = _keys(monitor.alerts({}, {"battery": {"soc": 18.0}}))["battery"]
    assert battery["text"] == "Battery 18%" and battery["args"] == {"soc": "18"}
    assert monitor.alerts({}, {"battery": None}) == []
    assert monitor.alerts({}, {"battery": {"soc": None, "voltage": 50.0}}) == []
    assert monitor.alerts({}, {"battery": {"soc": float("nan")}}) == []


@pytest.mark.parametrize("temp, level", [
    (40.0, None), (60.0, None), (60.5, "yellow"), (70.0, "yellow"), (70.5, "red"),
])
def test_temperature_boundaries(temp, level):
    for field in ("joint_temperature", "board_temperature"):
        out = _keys(monitor.alerts({}, {field: {"left_knee": temp}}))
        if level is None:
            assert "temp:left_knee" not in out
        else:
            assert out["temp:left_knee"]["level"] == level


def test_temperature_each_joint_and_board():
    st = {"joint_temperature": {"left_knee": 72.0, "right_knee": 65.0, "waist": None,
                                "nan": float("nan"), "cool": 30.0},
          "board_temperature": {"main": 61.0}}
    out = _keys(monitor.alerts({}, st))
    assert set(out) == {"temp:left_knee", "temp:right_knee", "temp:main"}
    assert out["temp:left_knee"] == {"level": "red", "key": "temp:left_knee",
                                     "section": "health", "text": "left_knee temperature 72 °C",
                                     "args": {"name": "left_knee", "value": "72"}}
    assert out["temp:right_knee"]["level"] == out["temp:main"]["level"] == "yellow"


def test_joint_faults():
    out = _keys(monitor.alerts({}, {"joint_faults": {"left_knee": 0x21, "waist": 4}}))
    assert set(out) == {"joint_fault:left_knee", "joint_fault:waist"}
    assert out["joint_fault:left_knee"]["level"] == "red"
    assert out["joint_fault:left_knee"]["text"] == "Joint fault left_knee 0x21"
    assert out["joint_fault:left_knee"]["args"] == {"name": "left_knee", "code": "0x21"}
    assert monitor.alerts({}, {"joint_faults": {}}) == []


# ------------------------------------------------------------------ safety rules

def test_fault_estop_preempted():
    out = _keys(monitor.alerts({"estopped": True, "lease_note": "preempted by teleop"},
                               {"fault": "damped"}))
    assert set(out) == {"fault", "estop", "preempted"}
    assert out["fault"]["level"] == out["estop"]["level"] == "red"
    assert out["fault"]["text"] == "Robot fault: damped"
    assert out["fault"]["args"] == {"fault": "damped"}
    assert out["estop"]["text"] == "E-stopped" and out["estop"]["args"] == {}
    assert out["preempted"] == {"level": "yellow", "key": "preempted", "section": "safety",
                                "text": "preempted by teleop",
                                "args": {"note": "preempted by teleop"}}
    assert monitor.alerts({"estopped": False, "lease_note": ""}, {"fault": None}) == []


def _audit(refused, reason=None):
    return {"audit": {"refused": refused,
                      "last_refusal": {"reason": reason} if reason else None}}


def test_refused_only_on_an_increase():
    cur = _audit(5, "lease busy")
    out = _keys(monitor.alerts({}, cur, _audit(3)))
    assert out["refused"]["level"] == "yellow"
    assert out["refused"]["text"] == "Arbiter refused +2: lease busy"
    assert out["refused"]["args"] == {"n": 2, "reason": "lease busy"}
    assert monitor.alerts({}, cur, _audit(5)) == []          # unchanged
    assert monitor.alerts({}, _audit(1), _audit(5)) == []    # went down (a new robot)
    assert monitor.alerts({}, cur, None) == []               # no previous status
    assert monitor.alerts({}, cur, {"audit": None}) == []    # previous didn't report it


def _sim(rejected=0, errors=0, rows=0, reason=None):
    return {"safety": {"sim_check": {"rejected": rejected, "errors": errors,
                                     "failures_in_row": rows, "last_reason": reason}}}


def test_sim_check_only_on_an_increase():
    out = _keys(monitor.alerts({}, _sim(2, 1, reason="collision"), _sim(1, 0)))
    assert out["sim_check"]["level"] == "yellow"
    assert out["sim_check"]["text"] == "Sim pre-check rejected +2: collision"
    assert out["sim_check"]["args"] == {"n": 2, "reason": "collision"}
    out = _keys(monitor.alerts({}, _sim(0, 3), _sim(0, 2)))
    assert out["sim_check"]["text"] == "Sim pre-check rejected +1: "
    assert out["sim_check"]["args"] == {"n": 1, "reason": ""}
    assert monitor.alerts({}, _sim(2, 1), _sim(2, 1)) == []
    assert monitor.alerts({}, _sim(0, 0), _sim(2, 1)) == []
    assert monitor.alerts({}, _sim(2, 1), None) == []


def test_sim_check_row():
    out = _keys(monitor.alerts({}, _sim(rows=3), _sim(rows=3)))
    assert set(out) == {"sim_check_row"}
    assert out["sim_check_row"]["level"] == "red"
    assert out["sim_check_row"]["text"] == "Sim pre-check failed 3 times in a row"
    assert out["sim_check_row"]["args"] == {"n": 3}
    assert monitor.alerts({}, _sim(rows=0)) == []


# ------------------------------------------------------------------ all together

def test_unreported_fields_give_no_alert():
    snap = {"control_hz": 50.0, "loop_hz": 50.0, "obs_age": 0.0, "sources": {},
            "error": "", "estopped": False, "lease_note": ""}
    assert monitor.alerts(snap, dict(EMPTY_STATUS), dict(EMPTY_STATUS), {}, {}) == []
    assert monitor.alerts({}, {}) == []
    nones = {k: None for k in EMPTY_STATUS}
    assert monitor.alerts({k: None for k in snap}, nones, nones, {}, {}) == []


def test_every_rule_red_first_with_its_section():
    snap = {"control_hz": 50.0, "loop_hz": 30.0, "obs_age": 1.5, "error": "boom",
            "estopped": True, "lease_note": "preempted by x",
            "sources": {"body": {"age": 0.2, "seq": 3}}}
    cur = {"battery": {"soc": 15.0}, "joint_temperature": {"left_knee": 72.0, "a": None},
           "board_temperature": {"main": 65.0}, "joint_faults": {"left_knee": 0x21},
           "fault": "damped", "audit": {"refused": 3, "last_refusal": {"reason": "busy"}},
           "safety": {"sim_check": {"rejected": 2, "errors": 0, "failures_in_row": 3}}}
    prev = {"audit": {"refused": 1}, "safety": {"sim_check": {"rejected": 1, "errors": 0}}}
    out = monitor.alerts(snap, cur, prev, monitor.limits(50.0), {"body": 2.3})
    assert set(_keys(out)) == {
        "loop_error", "loop_hz", "obs_age", "stale:body", "stopped:body", "battery",
        "temp:left_knee", "temp:main", "joint_fault:left_knee", "fault", "estop", "preempted",
        "refused", "sim_check", "sim_check_row"}
    _check_shape(out)
    levels = [a["level"] for a in out]
    n_red = levels.count("red")
    assert 0 < n_red < len(levels)
    assert levels == ["red"] * n_red + ["yellow"] * (len(levels) - n_red)
    # Stable within a level: link before health before safety.
    order = ["link", "health", "safety"]
    for lv in ("red", "yellow"):
        secs = [order.index(a["section"]) for a in out if a["level"] == lv]
        assert secs == sorted(secs)


# ------------------------------------------------------------------ limits

def test_limits():
    lim = monitor.limits(50.0, ["left_hand", "right_hand"],
                         {"head": 30.0, "wrist": None, "depth": 0})
    assert lim == pytest.approx({"body": 0.06, "left_hand": 0.06, "right_hand": 0.06,
                                 "head": 0.1})
    assert monitor.STALE_PERIODS == 3.0
    assert monitor.limits(None, ["left_hand"], {"head": 15.0}) == pytest.approx({"head": 0.2})
    assert monitor.limits(100.0) == pytest.approx({"body": 0.03})


# ------------------------------------------------------------------ on the toy body

ROBOT_CALLS = ("get_status", "command_events", "list_robot_skills")


def _toy_factory(calls=None, status=None):
    """A ``robot_factory`` for hiRobot's toy body that records which thread calls what.

    ``status(real) -> RobotStatus`` replaces what ``get_status`` returns.
    """
    from hirobot import make_robot

    def factory(config, mode, overrides):
        robot = make_robot(config, overrides=dict(overrides) if overrides else None)
        for name in ROBOT_CALLS:
            inner = getattr(robot, name)

            def wrapped(*a, _inner=inner, _name=name, **kw):
                if calls is not None:
                    calls.append((_name, threading.current_thread().name))
                out = _inner(*a, **kw)
                return status(out) if (_name == "get_status" and status) else out
            setattr(robot, name, wrapped)
        return robot
    return factory


def _client(factory):
    return TestClient(create_app(session_factory=lambda c, m, o: Session(
        c, m, o, robot_factory=factory)))


@pytest.fixture
def fast_status(monkeypatch):
    """Poll ``get_status()`` every 0.05 s instead of every second."""
    monkeypatch.setattr(session_mod, "STATUS_PERIOD", 0.05)


def test_status_409_without_a_session():
    with TestClient(create_app()) as client:
        assert client.get("/api/status").status_code == 409


def test_status_fields_and_sources_on_toy():
    with TestClient(create_app()) as client:
        assert client.post("/api/session", json={"config": "unitree_g1", "mode": "sim"}
                           ).status_code == 200
        try:
            s = client.app.state.sessions["session"]
            first = client.get("/api/status").json()
            assert STATUS_KEYS <= set(first)
            json.dumps(first, allow_nan=False)
            # Only the first poll (in _connect) so far: no rate yet.
            assert first["sources"]["body"]["hz"] is None
            assert isinstance(first["sources"]["body"]["seq"], int)
            assert first["sources"]["body"]["age"] >= 0
            assert first["limits"] == pytest.approx(
                {"body": 0.06, "left_hand": 0.06, "right_hand": 0.06})  # head has no fps
            assert first["t"] is not None and abs(first["t"] - time.time()) < 5
            assert first["board_temperature"] == {} and first["joint_faults"] == {}
            assert first["audit"]["refused"] == 0 and first["safety"]["audit"] == first["audit"]
            assert first["skill_running"] is False
            assert isinstance(first["alerts"], list)

            snap = s.snapshot()
            assert snap["control_hz"] == 50.0
            assert 0 <= snap["obs_age"] < 1.0
            assert "body" in snap["sources"]

            seq0 = first["sources"]["body"]["seq"]
            assert _wait(lambda: client.get("/api/status").json()["sources"]["body"]["seq"]
                         > seq0)
            # After the next poll (STATUS_PERIOD 1 s) the rate is filled in.
            assert _wait(lambda: client.get("/api/status").json()["sources"]["body"]["hz"]
                         is not None, timeout=3.0)
            hz = client.get("/api/status").json()["sources"]["body"]["hz"]
            assert 10 < hz < 80  # the toy body ticks at about control_hz (50)
        finally:
            client.delete("/api/session")


def test_no_stopped_alert_in_sim_without_control(fast_status):
    # A simulator steps only when it is sent an action, so its seq stands still once
    # the page lets go of control: that is not a stopped source.
    with TestClient(create_app()) as client:
        client.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
        try:
            assert client.post("/api/release").status_code == 200
            time.sleep(monitor.SOURCE_STOP_S + 0.5)
            keys = {a["key"] for a in client.get("/api/status").json()["alerts"]}
            assert not any(k.startswith("stopped:") for k in keys)
        finally:
            client.delete("/api/session")


def test_websocket_status_message(fast_status):
    with TestClient(create_app()) as client:
        client.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
        try:
            s = client.app.state.sessions["session"]
            # The claim after start() is in the audit once the control thread polls again.
            assert _wait(lambda: any(e["kind"] == "claim" for e in s.events()))
            with client.websocket_connect("/api/stream") as ws:
                msgs = [ws.receive_json() for _ in range(2)]
            obs = next(m for m in msgs if m["type"] == "obs")
            assert {"control_hz", "obs_age", "sources"} <= set(obs)
            st = next(m for m in msgs if m["type"] == "status")
            assert STATUS_KEYS <= set(st)
            assert isinstance(st["alerts"], list)
            assert any(e["kind"] == "claim" and e["lease"] == "hiui" for e in st["events"])
        finally:
            client.delete("/api/session")


def test_robot_reads_only_on_the_control_thread(fast_status):
    calls = []
    with _client(_toy_factory(calls)) as client:
        client.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
        try:
            assert _wait(lambda: sum(n == "get_status" for n, _ in calls) >= 3)
            n_before = len(calls)
            for _ in range(5):
                assert client.get("/api/status").status_code == 200
                client.get("/api/events")
                client.get("/api/session")
            with client.websocket_connect("/api/stream") as ws:
                [ws.receive_json() for _ in range(2)]
        finally:
            client.delete("/api/session")
    names = {n for n, _ in calls}
    assert names == set(ROBOT_CALLS), names
    assert {t for _, t in calls} == {"hiui-session"}, calls
    assert sum(n == "list_robot_skills" for n, _ in calls) == 1  # once, in _connect
    assert n_before > 0


def _fake_status(real):
    """Low battery, two hot joints, a joint fault, a board, and a refusal count that rises."""
    from hirobot import BatteryState
    from hirobot.core.types import CommandProgress

    _fake_status.n += 1
    temps = np.full(29, 35.0)
    temps[3] = 72.0             # left_knee: red
    temps[0] = 62.0             # left_hip_pitch: yellow
    temps[1] = np.nan           # left_hip_roll: unknown
    safety = dict(real.safety)
    safety["audit"] = {**safety.get("audit", {}), "refused": _fake_status.n,
                       "last_refusal": {"reason": "lease busy"}}
    safety["sim_check"] = {"rejected": 0, "errors": 0, "failures_in_row": 0,
                           "score": np.float32(0.5)}
    return real.model_copy(update={
        "battery": BatteryState(soc=8.0, voltage=float("nan")),
        "joint_temperature": temps, "joint_faults": {"left_knee": 0x21},
        "board_temperature": {"main_board": 65.0}, "safety": safety,
        "command": CommandProgress(mode="position", done=False),
        "extra": {"raw": np.arange(3), "nan": float("nan")},
    })


_fake_status.n = 0


def test_fake_robot_status_gives_alerts(fast_status):
    _fake_status.n = 0
    with _client(_toy_factory(status=_fake_status)) as client:
        client.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
        try:
            assert _wait(lambda: _fake_status.n >= 3)
            st = client.get("/api/status").json()
            json.dumps(st, allow_nan=False)
            assert st["battery"]["soc"] == 8.0 and st["battery"]["voltage"] is None
            assert st["joint_temperature"]["left_knee"] == 72.0
            assert st["joint_temperature"]["left_hip_roll"] is None
            assert len(st["joint_temperature"]) == 29
            assert st["max_joint_temperature"] == 72.0
            assert st["board_temperature"] == {"main_board": 65.0}
            assert st["joint_faults"] == {"left_knee": 0x21}
            assert st["command"]["mode"] == "position"
            assert st["extra"] == {"raw": [0, 1, 2], "nan": None}
            assert st["safety"]["sim_check"]["score"] == 0.5

            alerts = st["alerts"]
            _check_shape(alerts)
            out = _keys(alerts)
            assert out["battery"]["level"] == "red"
            assert out["temp:left_knee"]["level"] == "red"
            assert out["temp:left_hip_pitch"]["level"] == "yellow"
            assert out["temp:main_board"]["level"] == "yellow"
            assert "temp:left_hip_roll" not in out
            assert out["joint_fault:left_knee"]["text"] == "Joint fault left_knee 0x21"
            assert out["refused"]["text"] == "Arbiter refused +1: lease busy"
            assert out["refused"]["args"] == {"n": 1, "reason": "lease busy"}
            assert "sim_check" not in out and "sim_check_row" not in out
            levels = [a["level"] for a in alerts]
            assert levels == sorted(levels, key=lambda v: v != "red")

            assert client.post("/api/estop").status_code == 200
            assert "estop" in _keys(client.get("/api/status").json()["alerts"])
        finally:
            client.delete("/api/session")


def test_refused_alert_goes_away_when_the_count_stops(fast_status):
    """``refused`` compares this poll with the previous one, so a constant count is quiet."""
    calls = []
    s = Session("unitree_g1", "sim", robot_factory=_toy_factory(
        calls, status=lambda real: real.model_copy(update={"safety": {
            "audit": {"refused": 7, "last_refusal": {"reason": "x"}}}})))
    s.start()
    try:
        # Two polls with the same count: _connect's, then one STATUS_PERIOD later.
        assert _wait(lambda: sum(n == "get_status" for n, _ in calls) >= 2, timeout=4.0)
        assert s.status()["audit"]["refused"] == 7
        assert "refused" not in _keys(s.status()["alerts"])
    finally:
        s.close()


# ------------------------------------------------------------------ MuJoCo


G1_MJCF = os.path.expanduser(
    "~/.cache/hirobot/assets/unitree_ros/robots/g1_description/g1_29dof_rev_1_0.xml")


@pytest.mark.skipif(not os.path.isfile(G1_MJCF), reason="G1 MJCF not downloaded")
def test_mujoco_camera_source():
    pytest.importorskip("mujoco")
    with TestClient(create_app()) as client:
        r = client.post("/api/session", json={"config": "unitree_g1_mujoco", "mode": "sim"})
        assert r.status_code == 200, r.text
        try:
            st = client.get("/api/status").json()
            assert {"body", "head"} <= set(st["sources"])
            assert st["sources"]["head"]["seq"] >= 1
            assert "body" in st["limits"]
            json.dumps(st, allow_nan=False)
        finally:
            client.delete("/api/session")


# ------------------------------------------------------------------ --page


def test_cli_rejects_an_unknown_page(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--page", "nope", "--no-browser"])
    assert e.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_cli_opens_a_deep_linked_page(monkeypatch):
    import uvicorn

    opened, ran = [], []
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: ran.append(kw))
    assert cli.main(["--page", "info", "--port", "8699"]) == 0
    assert opened == ["http://127.0.0.1:8699/#info"]
    assert ran and ran[0]["port"] == 8699
    opened.clear()
    assert cli.main(["--port", "8699"]) == 0
    assert opened == ["http://127.0.0.1:8699/"]


def test_cli_pages_are_the_web_pages():
    import re
    from pathlib import Path

    html = (Path(cli.__file__).parent / "web" / "index.html").read_text(encoding="utf-8")
    pages = set(re.findall(r'data-page="([a-z]+)"', html))
    # "agent" is kept for old links: the app sends #agent to the overview's agent panel.
    assert set(cli.PAGES) == pages | {"agent"}
    assert 'id="page-agent"' not in html and 'id="ov-agent"' in html
