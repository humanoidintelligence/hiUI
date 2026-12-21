"""Agent buttons on fakes shaped as hiBench's real libero, robocasa and vln_ce episodes.

The shapes are what hiBench read over MCP on those suites on 2026-12-17: LIBERO's
``joint_pos`` is an 8-number model state, not joint angles; RoboCasa's GR1 has 29 named joints
and no end effector; VLN-CE takes ``base_velocity`` only and a zero velocity is STOP, which ends
the episode.
"""

import json
import time

import pytest

from fake_mcp import FakeMcp
from hiui.agent import actions as agent_mod
from hiui.agent import bench as ba

TOKEN = "tok-" + "y" * 40


def _wait(pred, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def make(tmp_path):
    made = []

    def make(robot, **kw):
        m = FakeMcp(TOKEN, robot=robot, **kw)
        link = tmp_path / f"link-{robot}"
        link.mkdir(mode=0o700)
        r = ba.BenchAgentRunner("ui/run1", link, TOKEN, lambda: True, log_dir=tmp_path / "log")
        made.append((m, r))
        (link / "episode.json").write_text(json.dumps(
            {"v": 1, "id": "ab01", "url": m.url, "state": "open", "benchmark": robot,
             "task_id": 0, "trial": 0, "seed": 0, "instruction": "do it", "max_steps": 300,
             "max_wall_s": None, "wait_s": 300.0, "simulated": True}))
        assert _wait(lambda: r.episode is not None and r.episode.client is not None)
        return m, r

    yield make
    for m, r in made:
        r.close()
        m.close()


def _done(a, timeout=10.0):
    assert _wait(lambda: a.status != "running", timeout), a.as_dict()
    return a


def test_libero_has_arm_and_gripper_and_no_joint_buttons(make):
    m, r = make("libero")
    st = r.page_state()
    ids = [g["id"] for g in st["groups"]]
    # joint_pos is LIBERO's 8-number model state (a list): no joint buttons, no readings.
    assert ids == ["arm:eef", "gripper:eef", "other", "episode"], ids
    assert st["joints"] == {} and st["bench_note"] == ""
    a = _done(r.submit("ee", {"ee": "eef", "d": [0.0, 0.0, -0.02]}))
    assert a.status == "done", a.as_dict()
    with pytest.raises(agent_mod.Refused):
        r.submit("joint", {"joint": "joint1", "d": 0.05})


def test_robocasa_gets_joint_buttons_for_its_29_joints(make):
    m, r = make("robocasa")
    st = r.page_state()
    assert [g["id"] for g in st["groups"]] == ["joints", "other", "episode"]
    assert st["groups"][0]["title"]["args"]["n"] == 29
    a = _done(r.submit("joint", {"joint": "j3", "d": 0.05}))
    assert a.status == "done" and a.result["key"] == "agent.res.joint", a.as_dict()
    act = next(s for n, s in m.calls if n == "send_actions")["actions"][0]
    # Every joint in the target, the others where they are; no gripper key (none in the obs).
    assert set(act["joint_target"]) == set(m.q) and "gripper" not in act


def test_joints_the_position_mode_ignores_get_no_buttons_and_are_refused(make):
    # LocoManiLab's G1 under amo: the WBC owns the legs (hiRobot ignored_joints, 3861f12).
    m, r = make("robocasa", ignored=["j0", "j1"])
    st = r.page_state()
    assert st["groups"][0]["title"]["args"]["n"] == 27
    names = {b["args"]["joint"] for b in st["groups"][0]["buttons"]}
    assert "j0" not in names and "j1" not in names and "j2" in names
    with pytest.raises(agent_mod.Refused):
        r.submit("joint", {"joint": "j0", "d": 0.05})
    a = _done(r.submit("joint", {"joint": "j2", "d": 0.05}))
    assert a.status == "done", a.as_dict()


def test_robodojo_gets_joints_and_both_grippers_and_no_arm_moves(make):
    m, r = make("robodojo", budget=400)
    st = r.page_state()
    ids = [g["id"] for g in st["groups"]]
    # Position only and no move_to_pose: no arm group; a gripper rides on a position action.
    assert ids == ["gripper:left", "gripper:right", "joints", "other", "episode"], ids
    assert st["groups"][2]["title"]["args"]["n"] == 12 and st["bench_note"] == ""
    with pytest.raises(agent_mod.Refused):
        r.submit("ee", {"ee": "left", "d": [0.0, 0.0, -0.02]})
    a = _done(r.submit("gripper", {"ee": "left", "to": 0.0}))
    assert a.status == "done" and a.result["args"]["got"] == 0.0, a.as_dict()
    acts = [x for n, s in m.calls if n == "send_actions" for x in s["actions"]]
    # Every step: all 12 joints where they were and both grippers (the other one unchanged).
    assert all(x["mode"] == "position" and set(x["joint_target"]) == set(m.q) for x in acts)
    assert all(x["gripper"]["right"] == 1.0 for x in acts) and acts[-1]["gripper"]["left"] == 0.0
    assert m.grips == {"left": 0.0, "right": 1.0}
    # A joint step afterwards keeps the left gripper closed.
    a = _done(r.submit("joint", {"joint": "right_joint2", "d": 0.05}))
    assert a.status == "done", a.as_dict()
    last = [x for n, s in m.calls if n == "send_actions" for x in s["actions"]][-1]
    assert last["gripper"] == {"left": 0.0, "right": 1.0}


def test_vln_ce_never_sends_a_zero_velocity(make):
    m, r = make("base", budget=100)
    r.submit("hold")
    assert _wait(lambda: r._current is None)
    a = _done(r.submit("move", {"dx": 0.25, "dy": 0}))
    assert a.status == "done"
    r.submit("turn", {"deg": 15})
    assert _wait(lambda: r._current is None)
    r.stop()
    for kind, args in (("move", {"dx": 0, "dy": 0}), ("turn", {"deg": 0})):
        with pytest.raises(agent_mod.Refused):
            r.submit(kind, args)
    vels = [x["base_velocity"] for n, s in m.calls if n == "send_actions" for x in s["actions"]]
    assert vels and all(any(v) for v in vels), vels   # [0, 0, 0] would be STOP
    # hold and stop go to the MCP tools (the driver's hold does nothing), never send_actions.
    assert ("hold", {}) in m.calls
