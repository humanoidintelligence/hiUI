"""Agent mode on a walking robot whose controller also tracks hand targets (hiWBC's
``g1_sonic_dex3``: SONIC takes ``CARTESIAN`` beside ``BASE_VELOCITY``, the Dex3 fingers are
free joints), and the featured picker's default motion controls.

Runs on hiRobot's toy G1 + Dex3 body under a small layer standing in for hiWBC's: no
simulator, no policy. The layer moves a hand to its ``CARTESIAN`` target at once and, like
SONIC, back to rest when no target comes.
"""

import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from hiui.robot.session import Session
from hiui.server import create_app

from test_agent import _done, _wait

REST = {"left_hand": [0.2, 0.2, 0.1, 0, 0, 0, 1], "right_hand": [0.2, -0.2, 0.1, 0, 0, 0, 1]}


def _layer(inner):
    """A whole-body controller stand-in over ``inner`` (see the module docstring)."""
    from hirobot import ControlMode
    from hirobot.control.layer import Layer

    class Hands(Layer):
        def __init__(self, inner):
            super().__init__(inner)
            self.sent, self.holds = [], 0
            self.pose = {k: np.array(v, float) for k, v in REST.items()}
            fingers = [j for e in inner.embodiment.end_effectors for j in e.joints]
            self._direct = tuple(fingers)

        @property
        def action_modes(self):  # type: ignore[override]
            return (ControlMode.BASE_VELOCITY, ControlMode.CARTESIAN)

        @property
        def direct_joints(self):  # type: ignore[override]
            return self._direct

        @property
        def base_velocity_limits(self):
            return [(-0.5, 0.5), (-0.3, 0.3), (-1.0, 1.0)]

        def get_observation(self):
            obs = self.inner.get_observation()
            obs.ee_poses = {k: v.copy() for k, v in self.pose.items()}
            return obs

        def _send_action(self, action):
            from hirobot import Action

            self.sent.append(action)
            targets = action.ee_targets or {}
            for k in self.pose:   # a hand not commanded goes back to rest (SONIC)
                self.pose[k] = np.asarray(targets.get(k, REST[k]), float)
            if action.joint_names is not None or action.gripper:
                # The free joints and the hands' opening go on to the body, as hiWBC does.
                q = np.asarray(self.inner.get_observation().joint_pos, float).copy()
                names = [j.name for j in self.embodiment.joints]
                if action.joint_names is not None:
                    for n, v in zip(action.joint_names, action.joint_target):
                        q[names.index(n)] = v
                self.inner.send_action(Action(mode=ControlMode.POSITION, joint_target=q,
                                              gripper=action.gripper))

        def hold(self):
            self.holds += 1
            self.pose = {k: np.array(v, float) for k, v in REST.items()}

    return Hands(inner)


@pytest.fixture
def hands(tmp_path):
    from hirobot import make_robot

    box = {}

    def factory(config, mode, overrides):
        box["r"] = _layer(make_robot("unitree_g1_dex3"))
        return box["r"]

    app = create_app(agent_log_dir=tmp_path / "agent",
                     session_factory=lambda c, m, o, **kw: Session(c, m, o, robot_factory=factory,
                                                                    **kw))
    with TestClient(app) as c:
        r = c.post("/api/session", json={"config": "unitree_g1_dex3", "mode": "sim", "agent": True})
        assert r.status_code == 200, r.text
        assert r.json()["walking"] and not r.json()["joint_control"]
        yield c, app.state.sessions["session"], box["r"]
        c.delete("/api/session")


def test_walking_hands_get_arm_and_gripper_groups(hands):
    c, s, _ = hands
    ids = [g["id"] for g in c.get("/api/agent/state").json()["groups"]]
    for want in ("base", "arm:left_hand", "arm:right_hand", "gripper:left_hand",
                 "gripper:right_hand", "skill" if s.describe()["skills"] else "base", "other"):
        assert want in ids, ids


def test_each_hands_finger_joints_are_a_group_of_their_own(hands):
    # The G1's free finger joints ("left_hand_thumb_0", ...) are one group per hand, not
    # one list of both hands under the arms.
    c, _, _ = hands
    groups = {g["id"]: g for g in c.get("/api/agent/state").json()["groups"]}
    assert "joints" not in groups, list(groups)
    for ee in ("left_hand", "right_hand"):
        g = groups[f"joints:{ee}"]
        assert g["fold"] and g["title"]["args"]["part"] == ee
        names = {b["args"]["joint"] for b in g["buttons"]}
        assert names and all(n.startswith(ee + "_") for n in names), names


def test_dex3_hands_report_a_gripper_reading(hands):
    # hiRobot maps Action.gripper to the Dex3 joints (grasp: open / closed) and reports
    # Observation.gripper: the hands are plain grippers to hiUI.
    _, s, _ = hands
    assert set(s.snapshot()["gripper"]) >= {"left_hand", "right_hand"}


def test_hand_move_is_sent_as_cartesian_and_kept(hands):
    c, s, robot = hands
    from hirobot import ControlMode

    x0 = c.get("/api/agent/state").json()["ee"]["left_hand"][0]
    a = c.post("/api/agent/actions", json={"kind": "ee", "args": {"ee": "left_hand",
                                                                    "d": [0.05, 0, 0]}}).json()
    done = _done(c, a["id"], timeout=10)
    assert done["status"] == "done", done
    carts = [x for x in robot.sent if x.mode == ControlMode.CARTESIAN]
    assert carts and all(set(x.ee_targets) == {"left_hand"} for x in carts)
    # After the move: still sent every tick, so the hand does not go back to rest.
    n = len(robot.sent)
    time.sleep(0.5)
    assert len(robot.sent) > n + 5 and robot.sent[-1].mode == ControlMode.CARTESIAN
    assert c.get("/api/agent/state").json()["ee"]["left_hand"][0] == pytest.approx(x0 + 0.05,
                                                                                 abs=0.006)
    # A walk with the hand held: CARTESIAN carries the walk command.
    a = c.post("/api/agent/actions", json={"kind": "move", "args": {"dx": 0.25}}).json()
    assert _wait(lambda: any(x.mode == ControlMode.CARTESIAN and x.base_velocity is not None
                             and x.base_velocity[0] > 0 for x in robot.sent[n:]))
    c.post("/api/agent/stop")
    _done(c, a["id"])
    # Hold ends the kept target: the controller stands, nothing more is sent.
    a = c.post("/api/agent/actions", json={"kind": "hold"}).json()
    assert _done(c, a["id"])["status"] == "done"
    assert not s._ee_target
    n = len(robot.sent)
    time.sleep(0.3)
    assert all(x.mode != ControlMode.CARTESIAN for x in robot.sent[n:])


def test_hand_close_and_open_go_as_the_gripper(hands):
    c, s, robot = hands
    a = c.post("/api/agent/actions", json={"kind": "gripper",
                                           "args": {"ee": "right_hand", "open": False}}).json()
    done = _done(c, a["id"])
    assert done["status"] == "done" and done["result"]["key"] == "agent.res.gripper"
    assert done["result"]["args"]["got"] < 0.2, done
    q = dict(zip(s.joint_names, s.snapshot()["joint_pos"]))
    assert abs(q["right_hand_index_1"]) > 1.0 and abs(q["left_hand_index_1"]) < 0.05
    assert any((x.gripper or {}).get("right_hand") == 0.0 for x in robot.sent)
    a = c.post("/api/agent/actions", json={"kind": "gripper",
                                           "args": {"ee": "right_hand", "open": True}}).json()
    done = _done(c, a["id"])
    assert done["result"]["args"]["got"] > 0.8, done


def test_a_person_taking_over_drops_the_kept_hand(hands):
    c, s, robot = hands
    a = c.post("/api/agent/actions", json={"kind": "ee", "args": {"ee": "right_hand",
                                                                    "d": [0, 0, 0.02]}}).json()
    _done(c, a["id"], timeout=10)
    assert s._ee_target
    c.post("/api/takeover")
    assert not s._ee_target


def test_a_person_closes_a_whole_hand_from_its_slider(hands):
    """The joints page's hand slider (POST /api/gripper): a person drags the right hand to 0
    while the agent holds the robot; that takes over first, and the fingers close."""
    c, s, robot = hands
    assert s.agent_control
    r = c.post("/api/gripper", json={"openings": {"right_hand": 0.0}})
    assert r.status_code == 200, r.text
    assert s.has_control and not s.agent_control and s.lease.name == "hiui"
    assert _wait(lambda: s.snapshot()["gripper"]["right_hand"] < 0.2), s.snapshot()["gripper"]
    q = dict(zip(s.joint_names, s.snapshot()["joint_pos"]))
    assert abs(q["right_hand_index_1"]) > 1.0 and abs(q["left_hand_index_1"]) < 0.05
    assert c.post("/api/gripper", json={"openings": {"right_hand": 1.0}}).status_code == 200
    assert _wait(lambda: s.snapshot()["gripper"]["right_hand"] > 0.8)
    r = c.post("/api/gripper", json={"openings": {"no_such_hand": 0.5}})
    assert r.status_code == 400 and "no_such_hand" in r.json()["detail"]
