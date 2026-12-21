"""Motion controls: a base config lists the ``wbc`` configs built on it; the page switches."""

import pytest
from fastapi.testclient import TestClient

from hiui import server
from hiui.robot import motion
from hiui.server import _robot_configs, create_app
from hiui.robot.session import Session


@pytest.fixture(autouse=True)
def fresh_index():
    motion.clear()
    yield
    motion.clear()


def _body(joints, name="toyg1"):
    js = "\n".join(f"          - {{name: {n}}}" for n in joints)
    return f"""
assembly:
  name: {name}
  parts:
    body:
      device: body
      control_hz: 50
      floating_base: true
      driver: {{type: toy}}
      joints:
{js}
"""


def _configs(tmp_path):
    """``(name, path)`` refs: a base, two wbc options of it, an orphan wbc, a plain child."""
    joints = ["j0", "j1", "j2"]
    (tmp_path / "base.yaml").write_text(_body(joints))
    (tmp_path / "hung.yaml").write_text(_body(joints))
    (tmp_path / "other.yaml").write_text(_body(joints, name="other"))
    (tmp_path / "walk.yaml").write_text("""
defaults: [./base.yaml]
layers:
  - {type: wbc, profile: echo/default, start_seconds: 0.0, joint_names: [j0, j1]}
""")
    (tmp_path / "walk2.yaml").write_text("""
defaults: [./base.yaml]
layers:
  - {type: wbc, profile: nope/none}
""")
    (tmp_path / "orphan_base.yaml").write_text(_body(joints))
    (tmp_path / "orphan.yaml").write_text("""
defaults: [./orphan_base.yaml]
layers:
  - {type: wbc, profile: echo/default, start_seconds: 0.0}
""")
    (tmp_path / "tuned.yaml").write_text("""
defaults: [./base.yaml]
assembly: {parts: {body: {control_hz: 100}}}
""")
    names = ["base", "hung", "other", "walk", "walk2", "orphan", "tuned"]
    return tuple((n, str(tmp_path / f"{n}.yaml")) for n in names)


@pytest.fixture
def synthetic(tmp_path, monkeypatch):
    refs = _configs(tmp_path)
    monkeypatch.setattr(server, "_picker_refs", lambda: refs)
    monkeypatch.setattr(server, "_config_ref", lambda name: dict(refs).get(name, name))
    return refs


def test_index_of_synthetic_configs(synthetic):
    index = motion.motion_index(synthetic)
    assert set(index) == {"base", "hung", "other", "orphan", "tuned"}
    walk, walk2 = index["base"]
    assert walk["id"] == "walk" and walk["profile"] == "echo/default"
    assert walk["joint_names"] == ["j0", "j1"] and walk["free_joints"] == ["j2"]
    # An unknown profile: listed, nothing known about it.
    assert walk2["id"] == "walk2" and walk2["joint_names"] is None
    assert walk2["free_joints"] is None and walk2["missing_files"] is None
    assert index["hung"] == [] and index["orphan"] == [] and index["tuned"] == []
    assert motion.active("walk", index) == "walk" and motion.active("base", index) == "none"
    assert motion.active("elsewhere", index) is None
    assert motion.base_of("walk", index) == "base"
    robots = motion.robot_names(synthetic)
    assert motion.sibling("hung", index, robots) == "base"
    assert motion.sibling("other", index, robots) is None
    assert motion.sibling("base", index, robots) is None


def test_picker_folds_options_into_their_base(synthetic):
    listed = {c["name"]: c for c in _robot_configs()}
    # The orphan's base is not listed, so it stays, tagged as whole-body controlled.
    assert set(listed) == {"base", "hung", "other", "orphan", "tuned"}
    assert listed["base"]["motion"] == ["walk", "walk2"]
    assert listed["hung"]["motion"] == [] and listed["tuned"]["motion"] == []
    assert listed["orphan"]["layers"] == ["wbc"]


def test_installed_hiwbc_configs():
    pytest.importorskip("hiwbc")
    index = server._motion_index()
    if "unitree_g1_mujoco_standing" not in index:
        pytest.skip("this hiRobot has no unitree_g1_mujoco_standing")
    opts = {o["id"]: o for o in index["unitree_g1_mujoco_standing"]}
    assert list(opts) == ["g1_sonic", "g1_unitree_loco"]
    assert opts["g1_sonic"]["profile"] == "sonic/unitree_g1" and opts["g1_sonic"]["description"]
    loco = opts["g1_unitree_loco"]
    assert len(loco["joint_names"]) == 12 and "left_elbow" in loco["free_joints"]
    assert isinstance(loco["missing_files"], list)   # the checkpoints may not be downloaded
    with TestClient(create_app()) as c:
        listed = {x["name"]: x for x in c.get("/api/configs").json()}
    assert "g1_sonic" not in listed and "g1_unitree_loco" not in listed
    assert listed["unitree_g1_mujoco_standing"]["motion"] == ["g1_sonic", "g1_unitree_loco"]
    assert listed["unitree_g1_mujoco"]["motion"] == []


@pytest.fixture
def client(synthetic):
    pytest.importorskip("hiwbc")
    from hirobot import make_robot

    # The toy body in every mode: "view" / "control" never open hardware here.
    app = create_app(session_factory=lambda c, m, o: Session(
        c, m, o, robot_factory=lambda *a: make_robot(c)))
    with TestClient(app) as c:
        yield c
        c.delete("/api/session")


def test_motion_needs_a_session(client):
    assert client.get("/api/motion").status_code == 409
    assert client.post("/api/motion", json={"id": "none"}).status_code == 409


def test_switch_between_joint_control_and_a_motion_control(client):
    info = client.post("/api/session", json={"config": "base", "mode": "sim"}).json()
    assert info["config_name"] == "base" and info["motion"] == "none"
    assert info["joint_control"] is True
    m = client.get("/api/motion").json()
    assert m["base"] == "base" and m["active"] == "none" and m["sibling"] is None
    assert m["switchable"] is True and m["reason"] is None and m["why"] == ""
    assert [o["id"] for o in m["options"]] == ["none", "walk", "walk2"]
    assert m["options"][0]["free_joints"] == ["j0", "j1", "j2"]

    r = client.post("/api/motion", json={"id": "walk"})
    assert r.status_code == 200, r.text
    info = r.json()
    assert info["walking"] is True and info["config_name"] == "walk" and info["motion"] == "walk"
    m = client.get("/api/motion").json()
    assert m["base"] == "base" and m["active"] == "walk"

    info = client.post("/api/motion", json={"id": "none"}).json()
    assert info["joint_control"] is True and info["config_name"] == "base"
    assert client.post("/api/motion", json={"id": "orphan"}).status_code == 400


def test_a_config_with_no_options_points_at_a_sibling(client):
    client.post("/api/session", json={"config": "hung", "mode": "sim"})
    m = client.get("/api/motion").json()
    assert m["base"] == "hung" and m["sibling"] == "base"
    assert [o["id"] for o in m["options"]] == ["none"]


def test_an_unlisted_config_has_no_motion_set(client, tmp_path):
    info = client.post("/api/session", json={"config": str(tmp_path / "base.yaml"),
                                             "mode": "sim"}).json()
    assert info["motion"] is None
    m = client.get("/api/motion").json()
    assert m["base"] is None and m["active"] is None and m["options"] == []


@pytest.mark.parametrize("mode", ["view", "control"])
def test_switching_only_in_sim(client, mode):
    r = client.post("/api/session", json={"config": "base", "mode": mode})
    assert r.status_code == 200, r.text
    m = client.get("/api/motion").json()
    assert m["switchable"] is False and m["reason"] == "real" and "simulation" in m["why"]
    assert client.post("/api/motion", json={"id": "walk"}).status_code == 403
