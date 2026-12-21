"""A whole-body-controlled robot (hiWBC's ``wbc`` layer): walk commands, not joint targets.

Uses hiWBC's ``echo/default`` profile (no checkpoint) on hiRobot's toy body with the
G1's 29 joints, so it needs hiwbc installed but no simulator or model.
"""

import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

pytest.importorskip("hiwbc")

from hiui.server import create_app  # noqa: E402
from hiui.robot.session import VELOCITY_LIMITS, Session  # noqa: E402


def _wbc_config(tmp_path, direct=()):
    """A toy-body G1 under the echo WBC layer; ``direct`` joints are left to the caller."""
    from hiwbc.configs.echo.default import G1_29

    driven = [n for n in G1_29 if n not in direct]
    joints = "\n".join(f"        - {{name: {n}}}" for n in G1_29)
    names = ", ".join(driven)
    path = tmp_path / "g1_echo.yaml"
    path.write_text(f"""
assembly:
  name: g1
  parts:
    body:
      device: body
      control_hz: 50
      floating_base: true
      driver: {{type: toy}}
      joints:
{joints}
layers:
  - type: wbc
    profile: echo/default
    start_seconds: 0.0
    joint_names: [{names}]
""")
    return str(path)


class Recorder:
    """Wraps a robot and records what goes through ``send_action`` / ``hold``."""

    def __init__(self, robot):
        self.robot, self.sent, self.holds = robot, [], 0
        inner_send, inner_hold = robot.send_action, robot.hold

        def send(action):
            self.sent.append(action)
            return inner_send(action)

        def hold():
            self.holds += 1
            return inner_hold()
        robot.send_action, robot.hold = send, hold


def _wait(pred, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def wbc(tmp_path):
    from hirobot import make_robot

    rec = {}

    def factory(config, mode, overrides):
        rec["r"] = Recorder(make_robot(config))
        return rec["r"].robot

    def build(direct=()):
        app = create_app(session_factory=lambda c, m, o: Session(c, m, o, robot_factory=factory))
        client = TestClient(app)
        r = client.post("/api/session", json={"config": _wbc_config(tmp_path, direct), "mode": "sim"})
        assert r.status_code == 200, r.text
        return client, r.json(), app.state.sessions["session"], rec["r"]
    clients = []
    yield lambda direct=(): clients.append(build(direct)) or clients[-1]
    for c, *_ in clients:
        c.delete("/api/session")
        c.close()


def test_describe_says_walking(wbc):
    _, info, s, _ = wbc()
    assert info["walking"] is True and info["joint_control"] is False
    assert info["direct_joints"] == []
    assert info["velocity_limits"] == [[-x, x] for x in VELOCITY_LIMITS]
    assert "base_velocity" in info["action_modes"] and "position" not in info["action_modes"]
    assert s.has_control


def test_no_position_commands_and_sliders_refused(wbc):
    client, _, s, rec = wbc()
    time.sleep(0.3)
    from hirobot import ControlMode

    assert all(a.mode != ControlMode.POSITION for a in rec.sent)
    r = client.post("/api/targets", json={"targets": {"left_elbow": 0.3}})
    assert r.status_code == 403 and "whole-body controller" in r.json()["detail"]
    assert s.last_error == ""


def test_walk_command_is_sent_clipped_and_times_out(wbc):
    client, _, s, rec = wbc()
    from hirobot import ControlMode

    rec.sent.clear()
    assert client.post("/api/velocity", json={"velocity": [5.0, 0.0, -5.0]}).status_code == 200
    assert _wait(lambda: any(a.mode == ControlMode.BASE_VELOCITY for a in rec.sent))
    v = next(a for a in rec.sent if a.mode == ControlMode.BASE_VELOCITY).base_velocity
    assert np.allclose(v, [VELOCITY_LIMITS[0], 0.0, -VELOCITY_LIMITS[2]])
    holds = rec.holds
    # No repeat: the command lapses after VELOCITY_TIMEOUT and the robot is told to stand.
    assert _wait(lambda: rec.holds > holds, timeout=2.0)
    assert s.snapshot()["velocity"] is None
    assert s.last_error == ""


def test_zero_velocity_stops_at_once(wbc):
    client, _, s, rec = wbc()
    from hirobot import ControlMode

    rec.sent.clear()
    client.post("/api/velocity", json={"velocity": [0.3, 0, 0]})
    assert _wait(lambda: any(a.mode == ControlMode.BASE_VELOCITY for a in rec.sent))
    holds = rec.holds
    client.post("/api/velocity", json={"velocity": [0, 0, 0]})
    assert _wait(lambda: rec.holds > holds)
    assert s.snapshot()["velocity"] is None


def test_bad_velocity(wbc):
    client, *_ = wbc()
    assert client.post("/api/velocity", json={"velocity": [1, 2]}).status_code == 400


def test_free_joints_ride_along(wbc):
    client, info, s, rec = wbc(direct=("left_wrist_yaw",))
    assert info["direct_joints"] == ["left_wrist_yaw"]
    rec.sent.clear()
    assert client.post("/api/targets", json={"targets": {"left_wrist_yaw": 0.2}}).status_code == 200
    # Standing: the free joints alone, no walk command with them.
    assert _wait(lambda: any(a.joint_names == ["left_wrist_yaw"] for a in rec.sent))
    alone = [a for a in rec.sent if a.joint_names]
    assert all(a.base_velocity is None for a in alone)
    # They stop once there: nothing more is sent for a standing robot.
    assert _wait(lambda: abs(s.snapshot()["sent"][s.joint_names.index("left_wrist_yaw")] - 0.2) < 1e-9)
    time.sleep(0.1)
    n = len(rec.sent)
    time.sleep(0.2)
    assert len(rec.sent) == n
    # Walking: they ride along with the walk command.
    client.post("/api/targets", json={"targets": {"left_wrist_yaw": -0.2}})
    rec.sent.clear()
    client.post("/api/velocity", json={"velocity": [0.1, 0, 0]})
    assert _wait(lambda: any(a.joint_names and a.base_velocity is not None for a in rec.sent))
    assert client.post("/api/targets", json={"targets": {"left_elbow": 0.2}}).status_code == 403


def test_walk_refused_on_a_joint_robot():
    with TestClient(create_app()) as c:
        info = c.post("/api/session", json={"config": "unitree_g1", "mode": "sim"}).json()
        assert info["walking"] is False and info["joint_control"] is True
        assert c.post("/api/velocity", json={"velocity": [0.1, 0, 0]}).status_code == 403
        c.delete("/api/session")


def test_estop_drops_the_walk(wbc):
    client, _, s, _ = wbc()
    client.post("/api/velocity", json={"velocity": [0.3, 0, 0]})
    client.post("/api/estop")
    assert s.snapshot()["velocity"] is None
    assert client.post("/api/velocity", json={"velocity": [0.3, 0, 0]}).status_code == 403


def test_velocity_limits_from_the_robot():
    from hiui.robot.session import _velocity_limits

    lim = _velocity_limits([(-0.3, 0.8), (-0.5, 0.5), (-1.0, 1.0)])
    assert lim.tolist() == [[-0.3, 0.8], [-0.5, 0.5], [-1.0, 1.0]]
    assert _velocity_limits([0.2, 0.1, 0.4]).tolist() == [[-0.2, 0.2], [-0.1, 0.1], [-0.4, 0.4]]
    # EngineAI's walking policy: forward only, no sideways step, turn while walking.
    engineai = [[0.0, 0.8], [0.0, 0.0], [-0.5, 0.5]]
    assert _velocity_limits(engineai).tolist() == engineai
    default = [[-x, x] for x in VELOCITY_LIMITS]
    # PM01 (hiWBC bde4df7): it does not walk below vx 0.4, so the range leaves 0 out.
    pm01 = [[0.4, 0.8], [0.0, 0.0], [-0.5, 0.5]]
    assert _velocity_limits(pm01).tolist() == pm01
    for bad in (None, [1, 2], [(0.5, 0.1)] * 3, [(-1, float("nan"))] * 3, "x",
                [(0, 0)] * 3, [0, 0, 0], [(0.0, 0.8), (0.2, 0.1), (-0.5, 0.5)]):
        assert _velocity_limits(bad).tolist() == default


def test_one_sided_and_zero_axes_clip_the_walk_command():
    from hiui.robot.session import _clip_velocity, _velocity_limits

    lim = _velocity_limits([[0.0, 0.8], [0.0, 0.0], [-0.5, 0.5]])
    v = _clip_velocity(np.array([-0.4, 0.3, 0.9]), lim)
    assert v.tolist() == [0.0, 0.0, 0.5]   # no backward, no sideways, turn capped


def test_a_range_without_zero_lifts_slow_commands_and_keeps_stand():
    from hiui.robot.session import _clip_velocity, _velocity_limits

    lim = _velocity_limits([[0.4, 0.8], [0.0, 0.0], [-0.5, -0.1]])
    assert _clip_velocity(np.array([0.2, 0.0, -0.05]), lim).tolist() == [0.4, 0.0, -0.1]
    assert _clip_velocity(np.array([1.0, 0.0, -0.9]), lim).tolist() == [0.8, 0.0, -0.5]
    # the other sign is not a direction the robot walks; 0 is stand
    assert _clip_velocity(np.array([-0.3, 0.0, 0.3]), lim).tolist() == [0.0, 0.0, 0.0]
    assert _clip_velocity(np.zeros(3), lim).tolist() == [0.0, 0.0, 0.0]


def test_configs_tag_wbc_layers(tmp_path):
    from hiui.server import _layer_types

    assert _layer_types(_wbc_config(tmp_path)) == ["wbc"]
    assert _layer_types("unitree_g1") == []


def test_hiwbc_configs_are_listed():
    """hiWBC's shipped configs are in the picker under their base config's ``motion``
    (found through hiRobot's list or hiWBC's ``robot_configs()``)."""
    from hiui.server import _config_ref, _plugin_configs, _robot_configs

    plugin = _plugin_configs()
    if not plugin:
        pytest.skip("this hiwbc has no robot_configs()")
    listed = {c["name"]: c for c in _robot_configs()}
    motions = {m for c in listed.values() for m in c["motion"]}
    for name, path in plugin.items():
        assert name in motions or (name in listed and "wbc" in listed[name]["layers"])
        assert name not in motions or name not in listed
        assert _config_ref(name) == path
    assert _config_ref("unitree_g1") == "unitree_g1"


def test_idle_step_while_standing(tmp_path):
    """_idle() calls robot.idle_step() (hiRobot 0.0.9), whoever holds the robot."""
    from hirobot import make_robot

    robot = make_robot(_wbc_config(tmp_path))
    calls = []
    object.__setattr__(robot, "idle_step", lambda: calls.append(1))
    s = Session.__new__(Session)
    s.robot = robot
    s._idle()
    assert calls == [1]


def _cell_config(tmp_path, layer_part="g1"):
    """An assembly: a toy G1 under the echo WBC layer (on part ``g1``) beside a toy arm."""
    from hiwbc.configs.echo.default import G1_29

    def body(names, floating):
        js = "\n".join(f"              - {{name: {n}}}" for n in names)
        return f"""
      assembly:
        parts:
          body:
            device: body
            control_hz: 50
            floating_base: {str(floating).lower()}
            driver: {{type: toy}}
            joints:
{js}"""
    path = tmp_path / "cell.yaml"
    path.write_text(f"""
assembly:
  name: cell
  parts:
    g1:{body(G1_29, True)}
    arm:{body(["a0", "a1", "a2"], False)}
layers:
  - type: wbc
    part: {layer_part}
    profile: echo/default
    start_seconds: 0.0
""")
    return str(path)


@pytest.fixture
def cell(tmp_path):
    from hirobot import make_robot

    rec = {}

    def factory(config, mode, overrides):
        rec["r"] = Recorder(make_robot(config))
        return rec["r"].robot

    app = create_app(session_factory=lambda c, m, o: Session(c, m, o, robot_factory=factory))
    client = TestClient(app)
    r = client.post("/api/session", json={"config": _cell_config(tmp_path), "mode": "sim"})
    assert r.status_code == 200, r.text
    yield client, r.json(), app.state.sessions["session"], rec["r"]
    client.delete("/api/session")
    client.close()


def test_a_part_with_a_wbc_layer_walks(cell):
    pytest.importorskip("hirobot.assembly.parts").PartView.layer   # hiRobot 0.0.9
    client, info, s, rec = cell
    from hirobot import ControlMode

    assert info["walking"] is True and s.walk_part == "g1"
    assert info["direct_joints"] == ["arm/a0", "arm/a1", "arm/a2"]
    assert client.post("/api/targets", json={"targets": {"g1/left_elbow": 0.2}}).status_code == 403
    rec.sent.clear()
    client.post("/api/targets", json={"targets": {"arm/a0": 0.3}})
    client.post("/api/velocity", json={"velocity": [0.3, 0, 0]})
    assert _wait(lambda: any(a.parts and "g1" in a.parts and "arm" in a.parts for a in rec.sent))
    a = next(a for a in rec.sent if a.parts and "g1" in a.parts and "arm" in a.parts)
    assert a.parts["g1"].mode == ControlMode.BASE_VELOCITY
    assert np.allclose(a.parts["g1"].base_velocity, [0.3, 0, 0])
    assert a.parts["arm"].mode == ControlMode.POSITION and len(a.parts["arm"].joint_target) == 3
    layer = s.robot.part("g1").layer
    assert layer.get_status().extra["wbc"]["mode"] == "command"
    holds = rec.holds
    client.post("/api/velocity", json={"velocity": [0, 0, 0]})
    assert _wait(lambda: rec.holds > holds)
    assert _wait(lambda: layer.get_status().extra["wbc"]["mode"] == "stand")
    # The arm reaches its target with the G1 standing.
    assert _wait(lambda: abs(s.robot.part("arm").get_observation().joint_pos[0] - 0.3) < 1e-6)
    assert s.last_error == ""


def test_a_deeper_wbc_layer_stays_read_only(tmp_path):
    from hiui.robot.session import Session as S
    from hirobot import make_robot

    cfg = _cell_config(tmp_path, layer_part="g1/body")
    try:
        robot = make_robot(cfg)
    except Exception:  # noqa: BLE001 - a hiRobot that refuses a layer that deep
        pytest.skip("layer on a nested part not supported")
    s = S(cfg, "sim", robot_factory=lambda *a: robot)
    assert s.walk_part is None and s.walking is False
