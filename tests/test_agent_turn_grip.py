"""End effector turns (``ee`` with ``rot_deg``) and gripper steps (``gripper`` with ``d`` / ``to``,
ramped) in agent mode: the button groups, the argument checks, the local robot (UR5e under IK)
and a hiBench episode (fake MCP)."""

import math
import time

import pytest
from fastapi.testclient import TestClient

from hiui.agent import actions as agent_mod
from hiui.server import create_app

from test_agent_wbc_hands import hands  # noqa: F401, F811 - the fixture


def _wait(pred, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


def _done(c, aid, timeout=8.0):
    out = {}

    def ended():
        out.update(c.get(f"/api/agent/actions/{aid}").json())
        return out["status"] != "running"
    assert _wait(ended, timeout), out
    return out


# ------------------------------------------------------------------ helpers and arguments


def test_turned_rotates_about_the_base_axes():
    q0 = [0.0, 0.0, 0.0, 1.0]
    q = agent_mod.turned(q0, [0, 0, math.radians(90)])
    assert q == pytest.approx([0, 0, math.sin(math.pi / 4), math.cos(math.pi / 4)], abs=1e-9)
    assert math.degrees(agent_mod.quat_angle(q0, q)) == pytest.approx(90)
    # Half the turn is half the angle; a turn in the base frame goes on the left.
    half = agent_mod.turned(q0, [0, 0, math.radians(90)], 0.5)
    assert math.degrees(agent_mod.quat_angle(q0, half)) == pytest.approx(45)
    qx = agent_mod.turned(q0, [math.radians(90), 0, 0])
    both = agent_mod.turned(qx, [0, 0, math.radians(90)])
    assert both == pytest.approx(agent_mod.quat_norm(agent_mod.quat_mul(q, qx)), abs=1e-9)


def test_ee_request_moves_or_turns_and_clips():
    args, clipped = agent_mod.ee_request("ee", {"ee": "a", "rot_deg": [0, 0, 90]})
    assert clipped and args == {"ee": "a", "rot_deg": [0.0, 0.0, agent_mod.LIMITS["ee_deg"]]}
    args, clipped = agent_mod.ee_request("ee", {"ee": "a", "rot_deg": [15, 0, 0]})
    assert not clipped and args["rot_deg"] == [15.0, 0.0, 0.0]
    args, clipped = agent_mod.ee_request("ee", {"ee": "a", "d": [0, 0, 0.05]})
    assert not clipped and args == {"ee": "a", "d": [0.0, 0.0, 0.05]}
    for bad in ({"ee": "a"}, {"ee": "a", "d": [0, 0, 0.01], "rot_deg": [1, 0, 0]},
                {"ee": "a", "rot_deg": [0, 0, 0]}, {"ee": "a", "rot_deg": [1, "x", 0]},
                {"ee": "a", "rot_deg": [1, 0]}, {"ee": "a", "rot_deg": [float("nan"), 0, 0]}):
        with pytest.raises(agent_mod.Refused):
            agent_mod.ee_request("ee", bad)


def test_gripper_request_steps_from_where_it_is():
    assert agent_mod.gripper_request({"ee": "g", "d": -0.25}, 1.0) == (
        {"ee": "g", "from": 1.0, "to": 0.75}, False)
    assert agent_mod.gripper_request({"ee": "g", "d": 0.25}, 0.9) == (
        {"ee": "g", "from": 0.9, "to": 1.0}, True)          # past fully open: clipped
    assert agent_mod.gripper_request({"ee": "g", "to": 0.4}, 1.0)[0]["to"] == 0.4
    # The old form: all or nothing at once (from == to, no ramp).
    assert agent_mod.gripper_request({"ee": "g", "open": False}, 1.0) == (
        {"ee": "g", "from": 0.0, "to": 0.0}, False)
    for bad in ({"ee": "g"}, {"ee": "g", "d": 0}, {"ee": "g", "d": True},
                {"ee": "g", "d": 0.1, "to": 0.5}, {"ee": "g", "open": 1},
                {"ee": "g", "to": float("inf")}):
        with pytest.raises(agent_mod.Refused):
            agent_mod.gripper_request(bad, 0.5)


def test_groups_have_turns_and_gripper_steps():
    arm = agent_mod.arm_group("ee")
    keys = [b["label"]["key"] for b in arm["buttons"]]
    for k in ("ee_up", "ee_roll_plus", "ee_roll_minus", "ee_pitch_plus", "ee_yaw_minus"):
        assert f"agent.btn.{k}" in keys
    turns = [b["args"]["rot_deg"] for b in arm["buttons"] if "rot_deg" in b["args"]]
    assert len(turns) == 6 * len(agent_mod.ROT_STEPS)
    assert [0.0, 0.0, -15.0] in [[float(x) for x in t] for t in turns]
    grip = agent_mod.gripper_group("ee")
    assert [b["args"]["d"] for b in grip["buttons"]] == [-0.25, -0.1, 0.1, 0.25]
    assert {b["label"]["key"] for b in grip["buttons"]} == {"agent.btn.grip_open",
                                                            "agent.btn.grip_close"}


def test_every_new_label_is_in_both_languages():
    from pathlib import Path

    js = (Path(agent_mod.__file__).resolve().parents[1] / "web" / "i18n.js").read_text()
    for k in ("ee_roll_plus", "ee_roll_minus", "ee_pitch_plus", "ee_pitch_minus",
              "ee_yaw_plus", "ee_yaw_minus", "grip_open", "grip_close"):
        assert js.count(f'"agent.btn.{k}"') == 2, k
    for k in ("ee_turned", "ee_turn_stalled", "timeout_ee_turn"):
        assert js.count(f'"agent.res.{k}"') == 2, k


def test_every_pad_label_is_in_both_languages():
    """The agent panel's gamepad (app.js AG_PAD, task 2026-12-20): a short name for each
    direction, in Chinese and English, for a button the server sends; and the part titles."""
    import re
    from pathlib import Path

    web = Path(agent_mod.__file__).resolve().parents[1] / "web"
    app, js = (web / "app.js").read_text(), (web / "i18n.js").read_text()
    start = app.index("const AG_PAD = {")
    dirs = set(re.findall(r'"([a-z_]+)"', app[start:app.index("};", start)])) - {"dot"}
    assert {"ee_forward", "ee_yaw_plus", "ee_roll_minus", "forward", "turn_left"} <= dirs
    for k in dirs:
        assert js.count(f'"agent.pad.{k}"') == 2, k
        assert js.count(f'"agent.btn.{k}"') == 2, k
    for k in ("move", "turn", "walk", "steer", "gripper", "gripper_of", "grip_close",
              "grip_open", "grip_close_short", "grip_open_short"):
        assert js.count(f'"agent.pad.{k}"') == 2, k
    assert js.count('"agent.tab.arms"') == 2


def test_pad_rows_line_up():
    """The gamepad grid the user chose (2026-12-20): up / down level with forward / back,
    each roll key in its yaw key's column, the steer keys in the walk cross's middle row,
    and a line between the parts of a pad."""
    import json
    import re
    from pathlib import Path

    web = Path(agent_mod.__file__).resolve().parents[1] / "web"
    app, css = (web / "app.js").read_text(), (web / "app.css").read_text()
    start = app.index("const AG_PAD = {")
    body = app[start + len("const AG_PAD = "):app.index("};", start) + 1]
    pad = json.loads(re.sub(r"(\w+):", r'"\1":', body).replace(",\n}", "\n}"))

    def at(grid, key):
        return next((r, c) for r, row in enumerate(grid) for c, k in enumerate(row) if k == key)

    move, turn = pad["move"], pad["turn"]
    assert at(move, "ee_up")[0] == at(move, "ee_forward")[0]
    assert at(move, "ee_down")[0] == at(move, "ee_back")[0]
    assert at(turn, "ee_roll_minus")[1] == at(turn, "ee_yaw_plus")[1]
    assert at(turn, "ee_roll_plus")[1] == at(turn, "ee_yaw_minus")[1]
    assert at(turn, "ee_roll_minus")[0] == at(turn, "ee_roll_plus")[0] > at(turn, "ee_pitch_plus")[0]
    assert at(pad["steer"], "turn_left")[0] == at(pad["walk"], "left")[0]
    assert ".ag-pad-sep {" in css and "grid-auto-rows: var(--pad-h" in css


# ------------------------------------------------------------------ the local robot


@pytest.fixture
def ur5e():
    pytest.importorskip("mink")
    pytest.importorskip("mujoco")
    from hiui.server import missing_model

    if missing_model("ur_ur5e_mujoco"):
        pytest.skip("UR5e MuJoCo model not installed")
    with TestClient(create_app()) as c:
        r = c.post("/api/session", json={"config": "ur_ur5e_mujoco", "mode": "sim", "agent": True})
        assert r.status_code == 200, r.text
        st = c.get("/api/agent/state").json()
        ee = next(g["id"] for g in st["groups"] if g["id"].startswith("arm:")).split(":", 1)[1]
        yield c, c.app.state.sessions["session"], ee
        c.delete("/api/session")


def test_arm_turns_in_place(ur5e):
    c, s, ee = ur5e
    p0 = list(s.snapshot()["ee_poses"][ee])
    a = c.post("/api/agent/actions", json={"kind": "ee", "args": {"ee": ee, "rot_deg": [0, 0, 15]}})
    assert a.status_code == 200, a.text
    done = _done(c, a.json()["id"], timeout=15)
    assert done["status"] == "done" and done["result"]["key"] == "agent.res.ee_turned", done
    p1 = list(s.snapshot()["ee_poses"][ee])
    want = agent_mod.turned(p0[3:], [0, 0, math.radians(15)])
    assert math.degrees(agent_mod.quat_angle(p1[3:], want)) < 2.0
    assert math.dist(p0[:3], p1[:3]) < 0.005
    assert done["result"]["args"]["turned_deg"] == pytest.approx(15, abs=2)


# ------------------------------------------------------------------ a walking robot's hand


def test_hand_closes_slowly_and_stops_midway(hands):  # noqa: F811
    c, s, robot = hands
    assert s.snapshot()["gripper"]["right_hand"] > 0.9
    a = c.post("/api/agent/actions", json={"kind": "gripper",
                                           "args": {"ee": "right_hand", "d": -0.25}}).json()
    assert a["args"]["to"] == pytest.approx(0.75, abs=0.02), a
    done = _done(c, a["id"])
    assert done["status"] == "done", done
    sent = [x.gripper["right_hand"] for x in robot.sent
            if (x.gripper or {}).get("right_hand") is not None]
    # Ramped: several values between where it was and the goal, not one jump.
    between = {round(v, 2) for v in sent if 0.76 < v < 0.99}
    assert len(between) >= 3, sorted({round(v, 2) for v in sent})
    assert s.gripper_command("right_hand") == pytest.approx(done["args"]["to"])
    # A full close, stopped partway, holds where the ramp got to.
    a = c.post("/api/agent/actions", json={"kind": "gripper",
                                           "args": {"ee": "right_hand", "to": 0.0}}).json()
    time.sleep(0.6)
    c.post("/api/agent/stop")
    done = _done(c, a["id"])
    assert done["status"] == "stopped", done
    assert 0.05 < s.gripper_command("right_hand") < 0.7


# ------------------------------------------------------------------ a hiBench episode


def test_bench_turn_is_move_to_pose_with_an_orientation(tmp_path):
    from test_benchagent import TOKEN, _finish, _open
    from fake_mcp import FakeMcp
    from hiui.agent import bench as ba

    m = FakeMcp(TOKEN)
    link = tmp_path / "link"
    link.mkdir(mode=0o700)
    r = ba.BenchAgentRunner("ui/run1", link, TOKEN, lambda: True, log_dir=tmp_path / "log")
    try:
        _open(r, m)
        arm = next(g for g in r.capabilities() if g["id"] == "arm:eef")
        assert any("rot_deg" in b["args"] for b in arm["buttons"])
        start = list(m.pose)
        a = _finish(r, r.submit("ee", {"ee": "eef", "rot_deg": [0, 0, 15]}))
        assert a.status == "done" and a.result["key"] == "agent.res.ee_turned", a.as_dict()
        name, args = m.calls[-1]
        assert name == "move_to_pose"
        goal = args["targets"]["eef"]
        assert goal[:3] == pytest.approx(start[:3])
        assert math.degrees(agent_mod.quat_angle(start[3:], goal[3:])) == pytest.approx(15)
        assert args["orientation_tolerance"] == ba.EE_ROT_TOL
        assert args["max_angular_speed"] == ba.EE_ROT_SPEED
        assert a.result["args"]["turned_deg"] == pytest.approx(15, abs=0.1)
        # A gripper step is a ramp, one command per step, then the settle steps.
        n = len(m.calls)
        a = _finish(r, r.submit("gripper", {"ee": "eef", "d": -0.25}))
        assert a.status == "done" and a.args == {"ee": "eef", "from": 1.0, "to": 0.75}
        sent = [x["gripper"]["eef"] for nm, ar in m.calls[n:] if nm == "send_actions"
                for x in ar["actions"]]
        ramp = round(0.25 / agent_mod.GRIPPER_RATE * 10)          # 10 Hz in the fake
        assert len(sent) == ramp + round(ba.GRIPPER_S * 10)
        assert sent[:ramp] == pytest.approx([1.0 - 0.25 * (i + 1) / ramp for i in range(ramp)])
        assert set(sent[ramp:]) == {0.75}
        # The next move carries the commanded opening.
        _finish(r, r.submit("ee", {"ee": "eef", "d": [0, 0, 0.01]}))
        assert m.calls[-1][1]["gripper"] == {"eef": 0.75}
    finally:
        r.close()
        m.close()
