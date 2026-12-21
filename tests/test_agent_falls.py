"""Agent mode refuses a simulated robot that stands free with no balance controller (user's
choice A, 2026-12-18), and joint buttons take a joint's type from the MuJoCo model.

The robot is hiRobot's toy body with a small MuJoCo model attached as ``model`` (what a
``MujocoView`` has), so no model files are needed.
"""

import pytest
from fastapi.testclient import TestClient

from hiui.agent import actions as agent_mod
from hiui.server import create_app
from hiui.robot.session import Session

mujoco = pytest.importorskip("mujoco")


def _model(free: bool, joints=(("left_elbow", "hinge"), ("left_hip_pitch", "hinge")),
           blocks: int = 0):
    """A MuJoCo model with ``joints`` (``name`` or ``name_joint``, as hiRobot's models name
    them), under a free joint when ``free``; ``blocks`` loose objects on free joints of
    their own (a table scene's blocks)."""
    body = "".join(
        f'<body pos="0 0 {0.1 * (i + 1)}"><joint name="{n}" type="{t}" axis="0 0 1"/>'
        f'<geom size="0.02" mass="0.1"/></body>' for i, (n, t) in enumerate(joints))
    root = '<freejoint name="root"/>' if free else ""
    loose = "".join(f'<body name="block{i}" pos="0.3 {0.1 * i} 0.8"><freejoint/>'
                    f'<geom type="box" size="0.02 0.02 0.02" mass="0.05"/></body>'
                    for i in range(blocks))
    return mujoco.MjModel.from_xml_string(
        f'<mujoco><worldbody><body name="base" pos="0 0 1">{root}'
        f'<geom size="0.05" mass="1"/>{body}</body>{loose}</worldbody></mujoco>')


def _factory(model):
    from hirobot import make_robot

    def build(c, m, o, **kw):
        def robot(*a):
            r = make_robot(c)
            r.model = model
            return r
        return Session(c, m, o, robot_factory=robot, **kw)
    return build


def test_a_free_standing_robot_without_balance_control_is_refused():
    with TestClient(create_app(session_factory=_factory(_model(free=True)))) as c:
        r = c.post("/api/session", json={"config": "unitree_g1", "mode": "sim", "agent": True})
        assert r.status_code == 200, r.text
        s = c.app.state.sessions["session"]
        assert s.falls_unbalanced() and not s.agent_control   # not handed to the agent
        st = c.get("/api/agent/state").json()
        assert st["allowed"] is False and st["groups"] == []
        assert agent_mod.FALLS in st["why"]
        assert st["why_text"]["key"].startswith("agent.why.falls")
        # Neither a hand-back nor an action gets through.
        r = c.post("/api/agent/start")
        assert r.status_code == 403 and agent_mod.FALLS in r.json()["detail"]
        assert c.post("/api/agent/actions", json={"kind": "hold"}).status_code == 403
        c.delete("/api/session")


def test_a_welded_robot_is_not_refused():
    """No free joint (``sim.fixed_base``, or hiUI welding it): agent mode runs."""
    with TestClient(create_app(session_factory=_factory(_model(free=False)))) as c:
        c.post("/api/session", json={"config": "unitree_g1", "mode": "sim", "agent": True})
        s = c.app.state.sessions["session"]
        assert not s.falls_unbalanced() and s.agent_control
        st = c.get("/api/agent/state").json()
        assert st["allowed"] and st["why_text"] is None
        c.delete("/api/session")


def test_loose_objects_on_a_table_do_not_make_a_fixed_arm_fall():
    """A table scene (hiRobot's agilex_piper_dual_mujoco, franka_fr3_hand_mujoco) has blocks
    on free joints; the arm itself is welded, so agent mode runs."""
    with TestClient(create_app(session_factory=_factory(_model(free=False, blocks=2)))) as c:
        c.post("/api/session", json={"config": "unitree_g1", "mode": "sim", "agent": True})
        s = c.app.state.sessions["session"]
        assert not s.falls_unbalanced() and s.agent_control
        c.delete("/api/session")
    # A free-standing robot beside the blocks is still refused.
    with TestClient(create_app(session_factory=_factory(_model(free=True, blocks=2)))) as c:
        c.post("/api/session", json={"config": "unitree_g1", "mode": "sim", "agent": True})
        assert c.app.state.sessions["session"].falls_unbalanced()
        c.delete("/api/session")


def test_a_robot_under_a_wbc_layer_is_not_refused(tmp_path, monkeypatch):
    """A whole-body controller walks it (G1 walking): agent mode runs, free joint or not."""
    pytest.importorskip("hiwbc")
    from hiwbc.robot import WbcRobot
    from test_walking import _wbc_config

    from hirobot import make_robot

    # hiRobot lets no layer set attributes on the robot below it: the layer's model (read
    # through from below) is patched here instead, a model with a free joint.
    free = _model(free=True)
    monkeypatch.setattr(WbcRobot, "model", property(lambda self: free))
    build = lambda c, m, o, **kw: Session(c, m, o, robot_factory=lambda *a: make_robot(c), **kw)  # noqa: E731
    with TestClient(create_app(session_factory=build)) as c:
        r = c.post("/api/session", json={"config": _wbc_config(tmp_path), "mode": "sim",
                                         "agent": True})
        assert r.status_code == 200, r.text
        s = c.app.state.sessions["session"]
        assert s.walking and not s.falls_unbalanced() and s.agent_control
        assert any(g["id"] == "base" for g in c.get("/api/agent/state").json()["groups"])
        c.delete("/api/session")


def test_the_refusal_names_what_to_use_instead():
    class S:
        mode = "sim"
        agent_alternative = None

        def falls_unbalanced(self):
            return True
    s = S()
    assert agent_mod.refusal(s) == {"key": "agent.why.falls", "args": {}}
    s.agent_alternative = ("x_loco", "wbc")
    assert agent_mod.refusal(s) == {"key": "agent.why.falls_wbc", "args": {"config": "x_loco"}}
    assert "use x_loco (hiWBC motion control)" in agent_mod.allowed(s)
    s.agent_alternative = ("x", "fixed")
    assert agent_mod.refusal(s)["key"] == "agent.why.falls_fixed"
    assert "use x (base fixed in place)" in agent_mod.allowed(s)


def test_the_alternative_comes_from_the_config_facts():
    """Each preset that stands free with no layers: its motion control when hiWBC ships one
    (a config whose defaults: is the preset, with a wbc layer), else a config of the same
    robot model whose base sim mode welds. Read from the configs, so a motion control
    hiWBC adds later is picked up with no change here."""
    from hirobot.loading.tree import DeviceSpec, load_robot

    from hiui.robot import motion
    from hiui.server import _agent_alternative, _motion_index, _picker_refs, _welded

    index = _motion_index()
    refs = dict(_picker_refs())
    robots = motion.robot_names(_picker_refs())
    checked = 0
    for name, ref in refs.items():
        try:
            spec = load_robot(ref)
        except Exception:  # noqa: BLE001 - not a candidate
            continue
        floating = any(isinstance(d, DeviceSpec) and d.kind == "body"
                       and d.fields.get("floating_base") for _, d in spec.root.walk())
        if spec.sim is None or not floating or spec.layers or spec.sim.get("fixed_base"):
            continue
        alt = _agent_alternative(name)
        checked += 1
        options = [o["id"] for o in index.get(name) or ()]
        if alt is not None and alt[1] == "wbc":
            assert alt[0] in options
        else:
            assert not options or alt is None
            if alt is not None:
                assert robots[alt[0]] == robots[name] and _welded(refs[alt[0]])
    if not checked:
        pytest.skip("no preset stands free without a balance controller")


def test_a_joints_type_comes_from_the_model():
    """A hinge with a narrow range is in degrees, a slide in cm, from the model's joint type;
    with no model the limit span decides (PRISMATIC_SPAN)."""
    model = _model(False, (("left_elbow", "slide"), ("left_hip_pitch_joint", "hinge")))
    with TestClient(create_app(session_factory=_factory(model))) as c:
        c.post("/api/session", json={"config": "unitree_g1", "mode": "sim", "agent": True})
        s = c.app.state.sessions["session"]
        joints = {j["name"]: j for j in s.describe()["joints"]}
        assert joints["left_elbow"]["slide"] is True
        assert joints["left_hip_pitch"]["slide"] is False   # found as left_hip_pitch_joint
        assert "slide" not in joints["right_elbow"]          # not in the model
        found = {j["name"]: j["prismatic"] for j in agent_mod.agent_joints(s)}
        assert found["left_elbow"] and not found["left_hip_pitch"]
        c.delete("/api/session")
    assert agent_mod.prismatic([-0.05, 0.05], False) is False   # Beni's head roll
    assert agent_mod.prismatic([-3.0, 3.0], True) is True
    assert agent_mod.prismatic([0.0, 0.04]) and not agent_mod.prismatic([-3.0, 3.0])


def test_a_walk_is_no_slower_than_the_slowest_the_robot_walks():
    """A range that excludes 0 (PM01's vx (0.4, 0.8)): the agent walks at no less than 0.4."""
    import numpy as np

    class S:
        velocity_limits = np.array([[0.4, 0.8], [0.0, 0.0], [-0.5, 0.5]])
    r = agent_mod.AgentRunner.__new__(agent_mod.AgentRunner)
    r.session = S()
    v = r._speeds()
    assert v[0] == pytest.approx(0.4) and v[1] == 0 and v[2] == pytest.approx(0.25)


def _runner(limits, hints):
    import numpy as np

    class S:
        velocity_limits = np.array(limits)
        locomotion = hints
    r = agent_mod.AgentRunner.__new__(agent_mod.AgentRunner)
    r.session = S()
    return r


def test_a_walk_starts_at_hiwbcs_start_speed():
    """hiWBC's start_speed (rp1: vx 0.3, vy 0.25) raises the speed, capped at the limit."""
    r = _runner([[-0.5, 0.5], [-0.3, 0.3], [-0.6, 0.6]],
                {"start_speed": {"vx": 0.3, "vy": 0.4}, "turn_in_place": True})
    v = r._speeds()
    assert v[0] == pytest.approx(0.3)      # 0.25 would not start it
    assert v[1] == pytest.approx(0.3)      # 0.4 is past the limit: the limit
    assert v[2] == pytest.approx(0.3)      # not measured: half the limit
    assert r._walk_to_turn() == 0.0


def test_a_robot_that_does_not_turn_in_place_walks_while_turning():
    """PM01: turn_in_place false, vx (0.4, 0.8): a turn walks forward at 0.4."""
    r = _runner([[0.4, 0.8], [0.0, 0.0], [-0.5, 0.5]],
                {"start_speed": {"vx": 0.3}, "turn_in_place": False})
    assert r._walk_to_turn() == pytest.approx(0.4)
    assert _runner([[-0.5, 0.5], [0, 0], [-1, 1]], None)._walk_to_turn() == 0.0
    # Cannot walk forward: turns on the spot anyway.
    assert _runner([[-0.5, 0.0], [0, 0], [-1, 1]], {"turn_in_place": False})._walk_to_turn() == 0.0


def test_locomotion_hints_from_hiwbc(tmp_path, monkeypatch):
    """motion.locomotion reads the wbc layer of the config and asks hiWBC's profile_info."""
    import sys
    import types

    from hiui.robot import motion

    cfg = tmp_path / "walker.yaml"
    cfg.write_text("defaults: [unitree_g1_mujoco]\nlayers:\n  - {type: wbc, profile: p/x}\n")
    fake = types.SimpleNamespace(profile_info=lambda p, o: {
        "description": "", "locomotion": {"start_speed": {"vx": 0.2}, "turn_in_place": True}})
    monkeypatch.setitem(sys.modules, "hiwbc", fake)
    assert motion.locomotion(str(cfg)) == {"start_speed": {"vx": 0.2}, "turn_in_place": True}
    plain = tmp_path / "plain.yaml"
    plain.write_text("defaults: [unitree_g1_mujoco]\n")
    assert motion.locomotion(str(plain)) is None


def test_a_walking_turn_gets_the_longer_time_limit():
    assert agent_mod.LIMITS["turn_walking_seconds"] > agent_mod.LIMITS["seconds"]
