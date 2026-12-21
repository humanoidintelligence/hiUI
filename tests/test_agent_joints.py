"""Agent joint buttons (hiui.agent.actions: the ``joints`` groups and the ``joint`` action), and agent
actions on a sim session not connected for the agent (a person hands it over).

Runs on hiRobot's toy body (no simulator).
"""

import math

import pytest
from fastapi.testclient import TestClient

from hiui.agent import actions as agent_mod
from hiui.server import create_app

from test_agent import _done, _wait


@pytest.fixture
def g1(tmp_path):
    """The toy G1, a normal sim connection (not connected for the agent)."""
    with TestClient(create_app(agent_log_dir=tmp_path / "agent")) as c:
        r = c.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
        assert r.status_code == 200, r.text
        yield c
        c.delete("/api/session")


def _joint_buttons(st):
    return [b for g in st["groups"] if g["id"].startswith("joints") for b in g["buttons"]]


def _q(c, name):
    s = c.app.state.sessions["session"]
    return s.snapshot()["joint_pos"][s.joint_names.index(name)]


def test_any_sim_session_has_the_panel_and_joint_buttons(g1):
    st = g1.get("/api/agent/state").json()
    assert st["allowed"] and not st["agent_control"]
    joints = [g for g in st["groups"] if g["id"].startswith("joints")]
    assert [g["id"] for g in joints] == ["joints"] and joints[0]["fold"]
    bs = joints[0]["buttons"]
    assert len(bs) == 2 * 29   # the G1's 29 joints, + and -
    assert bs[0]["args"] == {"joint": "left_hip_pitch", "d": agent_mod.JOINT_STEP_RAD}
    assert bs[1]["args"]["d"] == -agent_mod.JOINT_STEP_RAD
    assert bs[0]["label"] == {"key": "agent.btn.joint_plus",
                              "args": {"joint": "left_hip_pitch", "deg": 5}}
    assert set(st["joints"]) == {b["args"]["joint"] for b in bs}
    # Not handed to the agent yet: refused until a person does.
    r = g1.post("/api/agent/actions", json={"kind": "joint", "args": bs[0]["args"]})
    assert r.status_code == 403 and "does not hold" in r.json()["detail"]


def test_joint_step_moves_the_joint(g1):
    assert g1.post("/api/agent/start").status_code == 200
    q0 = _q(g1, "left_elbow")
    a = g1.post("/api/agent/actions",
                json={"kind": "joint", "args": {"joint": "left_elbow", "d": 0.0873}}).json()
    done = _done(g1, a["id"])
    assert done["status"] == "done", done
    assert done["result"]["key"] == "agent.res.joint"
    assert abs(_q(g1, "left_elbow") - (q0 + 0.0873)) < agent_mod.JOINT_TOL_RAD
    assert done["result"]["args"]["goal"] == round(math.degrees(q0 + 0.0873), 1)


def test_joint_step_is_clipped_and_kept_in_the_limits(g1):
    s = g1.app.state.sessions["session"]
    assert g1.post("/api/agent/start").status_code == 200
    a = g1.post("/api/agent/actions",
                json={"kind": "joint", "args": {"joint": "left_elbow", "d": 3.0}}).json()
    assert a["clipped"] and a["args"]["d"] == agent_mod.LIMITS["joint_rad"]
    _done(g1, a["id"])
    # Near the upper limit, a step stops at it and says so.
    lo, hi = next(j["limit"] for j in s.describe()["joints"] if j["name"] == "left_elbow")
    s.set_targets({"left_elbow": hi - 0.05})   # about 4 s at max_speed 0.5 rad/s
    assert _wait(lambda: abs(_q(g1, "left_elbow") - (hi - 0.05)) < 0.06, timeout=15.0)
    a = g1.post("/api/agent/actions",
                json={"kind": "joint", "args": {"joint": "left_elbow", "d": 0.17}}).json()
    done = _done(g1, a["id"])
    # The aim may not pass the limit, so the toy's steady error can leave it a little short.
    assert done["status"] == "done" and done["clipped"] and done["result"]["args"]["limit"]
    assert done["result"]["args"]["goal"] == round(math.degrees(hi), 1)
    assert abs(_q(g1, "left_elbow") - hi) < 0.06


def test_joint_action_bad_arguments(g1):
    g1.post("/api/agent/start")
    for args in ({"joint": "nope", "d": 0.1}, {"joint": "left_elbow", "d": 0},
                 {"joint": "left_elbow", "d": "x"}, {"joint": "left_elbow"}):
        assert g1.post("/api/agent/actions", json={"kind": "joint", "args": args}).status_code == 403


def test_joint_action_times_out():
    """A joint that does not follow (its target never reached) ends as timeout."""
    class Stuck:
        mode, joint_control, walking, direct_joints, velocity_joints = "sim", True, False, [], {}
        joint_names, estopped, agent_control, lease_note = ["j"], False, True, ""
        max_speed = 0.5
        targets = []

        def describe(self):
            return {"joints": [{"name": "j", "limit": [-3.0, 3.0]}], "parts": {}}

        def snapshot(self):
            return {"joint_pos": [0.0]}

        def set_targets(self, t):
            self.targets.append(t)

    t = [0.0]

    def clock():
        return t[0]

    def sleep(dt):
        t[0] += dt
    r = agent_mod.AgentRunner(Stuck(), clock=clock, sleep=sleep)
    a = agent_mod.AgentAction(id=1, kind="joint", args={"joint": "j", "d": 0.1})
    r._run_joint(a)
    # Not getting closer: ends as stalled before the timeout, at 0.0.
    assert a.result["key"] == "agent.res.joint_stalled" and a.result["args"]["at"] == 0.0
    assert Stuck.targets[0] == {"j": 0.1}
    # After the path: aims past the goal, at most JOINT_BIAS_RAD.
    assert 0.1 < Stuck.targets[-1]["j"] <= 0.1 + agent_mod.JOINT_BIAS_RAD + 1e-9


def test_prismatic_and_walking_joints():
    assert agent_mod.prismatic([0.0, 0.04]) and not agent_mod.prismatic([-3.0, 3.0])
    assert not agent_mod.prismatic(None)

    class Walker:
        joint_control, walking = False, True
        direct_joints, velocity_joints, joint_names = ["arm"], {}, ["leg", "arm"]

        def describe(self):
            return {"joints": [{"name": "leg", "limit": None}, {"name": "arm", "limit": None}],
                    "parts": {}}
    assert [j["name"] for j in agent_mod.agent_joints(Walker())] == ["arm"]
