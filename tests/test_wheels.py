"""Velocity-driven joints (a wheel next to legs, as Mondo Beni's) and ``Observation.extra``.

A toy body with a kp-0 joint, wrapped so it takes ``Action.joint_velocity`` like hiRobot's
MuJoCo driver, and records what the session sends.
"""

import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from hiui.server import create_app
from hiui.robot.session import JOINT_VELOCITY_LIMIT, VELOCITY_TIMEOUT, Session, _extra, velocity_driven


def _wheel_config(tmp_path):
    path = tmp_path / "wheelie.yaml"
    path.write_text("""
device: body
control_hz: 50
floating_base: false
driver: {type: toy}
joints:
  - {name: hip, position_limit: [-1, 1]}
  - {name: wheel, drive: velocity}
model:
  mjcf: /nonexistent/wheelie.xml
  kp: [5.0, 0]
  kd: [0.1, 0.004]
""")
    return str(path)


class Wheely:
    """A toy robot that says it takes ``joint_velocity``; keeps what it was sent."""

    def __init__(self, robot):
        self.robot, self.sent = robot, []
        inner = robot.send_action
        robot.accepts_joint_velocity = True   # this instance only

        def send(action):
            self.sent.append(action)
            jv, action.joint_velocity = action.joint_velocity, None
            try:
                return inner(action)
            finally:
                action.joint_velocity = jv
        robot.send_action = send


@pytest.fixture
def wheelie(tmp_path):
    from hirobot import make_robot

    rec = {}

    def factory(config, mode, overrides):
        r = make_robot(config)
        rec["r"] = Wheely(r)
        return r

    app = create_app(session_factory=lambda c, m, o: Session(c, m, o, robot_factory=factory))
    client = TestClient(app)
    r = client.post("/api/session", json={"config": _wheel_config(tmp_path), "mode": "sim"})
    assert r.status_code == 200, r.text
    yield client, r.json(), app.state.sessions["session"], rec["r"]
    client.delete("/api/session")
    client.close()


def _wait(pred, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


def _last_dq(rec):
    a = rec.sent[-1]
    return None if a.joint_velocity is None else list(a.joint_velocity)


def test_velocity_driven_reads_joint_drive():
    class J:
        drive = "position"
    j = J()
    assert not velocity_driven(j)
    j.drive = "velocity"
    assert velocity_driven(j)


def test_describe_lists_the_wheel(wheelie):
    _, info, s, _ = wheelie
    assert info["velocity_joints"] == {"wheel": JOINT_VELOCITY_LIMIT}


def test_a_robot_without_joint_velocity_has_no_wheels(tmp_path):
    from hirobot import make_robot

    s = Session(_wheel_config(tmp_path), "sim", robot_factory=lambda c, m, o: make_robot(c))
    assert s.velocity_joints == {}


def test_wheel_command_goes_with_the_position_targets_and_goes_stale(wheelie):
    client, _, s, rec = wheelie
    assert client.post("/api/claim").status_code == 200
    r = client.post("/api/joint_velocity", json={"velocities": {"wheel": 50.0}})
    assert r.status_code == 200, r.text
    # clipped to the limit, the hip gets dq* 0
    assert _wait(lambda: rec.sent and _last_dq(rec) == [0.0, JOINT_VELOCITY_LIMIT])
    assert s.snapshot()["joint_velocity_cmd"] == {"wheel": JOINT_VELOCITY_LIMIT}
    # nobody repeats it: back to no velocity target within the timeout
    time.sleep(VELOCITY_TIMEOUT + 0.15)
    n = len(rec.sent)
    assert _wait(lambda: len(rec.sent) > n and _last_dq(rec) is None)
    assert s.snapshot()["joint_velocity_cmd"] == {"wheel": 0.0}


def test_wheel_zero_stops_and_bad_names_refused(wheelie):
    client, _, s, rec = wheelie
    client.post("/api/claim")
    client.post("/api/joint_velocity", json={"velocities": {"wheel": 2.0}})
    assert _wait(lambda: rec.sent and _last_dq(rec) == [0.0, 2.0])
    client.post("/api/joint_velocity", json={"velocities": {"wheel": 0.0}})
    assert s.snapshot()["joint_velocity_cmd"] == {"wheel": 0.0}
    assert client.post("/api/joint_velocity", json={"velocities": {"hip": 1.0}}).status_code == 400


def test_wheel_needs_control_and_estop_zeroes_it(wheelie):
    client, _, s, rec = wheelie
    client.post("/api/release")
    assert client.post("/api/joint_velocity", json={"velocities": {"wheel": 1.0}}).status_code == 403
    client.post("/api/claim")
    client.post("/api/joint_velocity", json={"velocities": {"wheel": 1.0}})
    assert s.snapshot()["joint_velocity_cmd"] == {"wheel": 1.0}
    client.post("/api/estop")
    assert s.snapshot()["joint_velocity_cmd"] == {"wheel": 0.0}
    assert client.post("/api/joint_velocity", json={"velocities": {"wheel": 1.0}}).status_code == 403


def test_release_zeroes_the_wheel(wheelie):
    client, _, s, _ = wheelie
    client.post("/api/claim")
    client.post("/api/joint_velocity", json={"velocities": {"wheel": 1.0}})
    client.post("/api/release")
    assert s.snapshot()["joint_velocity_cmd"] == {"wheel": 0.0}


def test_extra_keeps_numbers_and_small_arrays():
    out = _extra({
        "head_angular_velocity": np.array([0.1, -0.2, 0.3]),
        "contact": True, "battery": 12.5, "steps": np.int64(3),
        "image": np.zeros((8, 8, 3)), "label": "x", "names": ["a", "b"],
        "empty": np.zeros(0), "nan": float("nan"),
    })
    assert out == {"head_angular_velocity": [0.1, -0.2, 0.3], "contact": True,
                   "battery": 12.5, "steps": 3, "nan": None}
    assert _extra(None) == {} and _extra({}) == {}
