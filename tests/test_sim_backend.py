"""Sim mode: MuJoCo for every config whose bodies all have an MJCF, else hiRobot's toy body."""

import os

import pytest
from fastapi.testclient import TestClient

from hiui.robot import session as session_mod
from hiui.server import create_app
from hiui.robot.session import Session, sim_plan

pytest.importorskip("mujoco")

G1_MJCF = os.path.expanduser(
    "~/.cache/hirobot/assets/unitree_ros/robots/g1_description/g1_29dof_rev_1_0.xml")
needs_g1 = pytest.mark.skipif(not os.path.isfile(G1_MJCF), reason="G1 MJCF not downloaded")


def test_plan_welds_a_humanoid_and_leaves_an_arm_free():
    assert sim_plan("unitree_g1") == ("mujoco", {"fixed_base": ["body"]}, "")
    assert sim_plan("agilex_piper") == ("mujoco", {"fixed_base": []}, "")
    assert sim_plan("ur5e_dual") == ("mujoco", {"fixed_base": []}, "")


def test_plan_keeps_a_preset_and_says_why_for_the_toy():
    assert sim_plan("unitree_g1_mujoco") == ("preset", None, "")
    backend, sim, why = sim_plan("agibot_g1")
    assert (backend, sim) == ("toy", None) and "no model" in why
    # A plain URDF (no package_roots) runs in MuJoCo too; hiRobot adds the motors.
    assert sim_plan("fourier_gr1t1") == ("mujoco", {"fixed_base": ["body"]}, "")


def test_configs_list_what_sim_mode_gives():
    with TestClient(create_app()) as c:
        cfgs = {x["name"]: x for x in c.get("/api/configs").json()}
    assert cfgs["unitree_g1"]["sim"] and not cfgs["unitree_g1"]["sim_only"]
    assert cfgs["unitree_g1_mujoco"]["sim"] and cfgs["unitree_g1_mujoco"]["sim_only"]
    agibot = cfgs["agibot_g1"]
    assert not agibot["sim"] and not agibot["sim_only"] and agibot["sim_why"]


@needs_g1
def test_plain_config_runs_in_mujoco():
    s = Session("unitree_g1", "sim")
    try:
        s.start()
        d = s.describe()
        assert d["sim_backend"] == "mujoco" and d["sim_error"] == ""
        assert type(s.robot).__name__ != "ToyRobot"
    finally:
        s.close()


def test_toy_config_says_so():
    s = Session("agibot_g1", "sim")
    try:
        s.start()
        d = s.describe()
        assert d["sim_backend"] == "toy" and "no model" in d["sim_error"]
    finally:
        s.close()


def test_mujoco_that_fails_to_start_falls_back_to_the_toy(monkeypatch):
    real = session_mod._build

    class Broken:
        def __init__(self, robot):
            self._robot = robot

        def __getattr__(self, name):
            return getattr(self._robot, name)

        def connect(self):
            raise ValueError("joint 'left_hand_pinky' not found in the simulation world")

        def disconnect(self):
            pass

    def build(config, mode, overrides, sim=None):
        robot = real(config, mode, overrides)  # the toy, standing in for a MuJoCo robot
        return Broken(robot) if sim is not None else robot

    monkeypatch.setattr(session_mod, "_build", build)
    s = Session("agilex_piper", "sim")
    try:
        s.start()
        d = s.describe()
        assert d["sim_backend"] == "toy" and "left_hand_pinky" in d["sim_error"]
        assert not isinstance(s.robot, Broken) and s.has_control
    finally:
        s.close()


def _preset_without_model(tmp_path, mjcf=None):
    """A ``*_mujoco``-style preset (its own ``sim:``) whose MJCF is ``mjcf``, by default a
    file that is not on this machine."""
    mjcf = mjcf or tmp_path / "missing" / "so100.xml"
    stem = str(mjcf).rsplit("/", 1)[-1].rsplit(".", 1)[0]
    path = tmp_path / f"so100_{stem}_mujoco.yaml"
    path.write_text(f"""
assembly:
  name: so100-nomodel
  parts:
    body:
      from: body/robotstudio/so100
      overrides:
        driver: {{type: toy}}
        model: {{mjcf: {mjcf}}}
sim:
  viewer: false
""")
    return str(path)


def test_a_preset_without_its_model_says_so_and_does_not_connect(tmp_path):
    from hiui.server import missing_model

    config = _preset_without_model(tmp_path)
    why = missing_model(config)
    assert "not installed" in why and "so100.xml" in why
    assert str(tmp_path) not in why   # no local path for the browser
    there = tmp_path / "there.xml"   # the file only needs to exist; CI has no models
    there.write_text("<mujoco/>")
    assert missing_model(_preset_without_model(tmp_path, there)) == ""
    client = TestClient(create_app())
    r = client.post("/api/session", json={"config": config, "mode": "sim"})
    assert r.status_code == 409 and r.json()["code"] == "model_missing", r.text
    assert r.json()["detail"] == why
    # The session there is stays: a refused connect does not close it.
    assert client.post("/api/session", json={"config": "unitree_g1", "mode": "sim"}).status_code == 200
    assert client.post("/api/session", json={"config": config, "mode": "sim"}).status_code == 409
    assert client.get("/api/session").json()["connected"] is True
    client.delete("/api/session")


def test_a_preset_whose_model_package_is_not_installed_says_so(tmp_path):
    """A ``pkg://`` model of a package that is not installed: refused as model_missing (409)
    with the package to install, not a 500 when MuJoCo starts."""
    from hiui.server import missing_model

    config = _preset_without_model(tmp_path, "pkg://hiui_no_such_pkg/mjcf/robot.xml")
    why = missing_model(config)
    assert "not installed" in why and "robot.xml" in why and "hiui_no_such_pkg" in why
    client = TestClient(create_app())
    r = client.post("/api/session", json={"config": config, "mode": "sim"})
    assert r.status_code == 409 and r.json()["code"] == "model_missing", r.text
    # A package that is installed: its path is a file, and that file is there.
    assert missing_model(_preset_without_model(tmp_path, "pkg://hiui/web/index.html")) == ""


def test_the_missing_model_hint_is_hirobots_when_it_has_one(monkeypatch):
    import hirobot.assets

    from hiui.server import model_hint

    monkeypatch.setattr(hirobot.assets, "fetch_hint", lambda p: f"put {p} in place")
    assert model_hint("x.xml") == "put x.xml in place"
    # a fetch_hint that fails: hiUI's own hint.
    monkeypatch.setattr(hirobot.assets, "fetch_hint", lambda p: 1 / 0)
    assert "hirobot assets" in model_hint("x.xml")
