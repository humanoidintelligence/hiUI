"""ik_plan: which sim robots get a mink_ik layer in agent mode, and with which frames.

The specs here are fakes (no hiRobot config is loaded): ``load_robot`` / ``load_config`` /
``spec_end_effectors`` are replaced, so these do not depend on what hiRobot ships.
"""

from types import SimpleNamespace

import pytest

from hiui.robot import session as S

pytest.importorskip("mink")


class _Dev:
    def __init__(self, mounts=None, mjcf="m.xml"):
        self.kind = "body"
        self.fields = {"model": {"mjcf": mjcf} if mjcf else {}, "mounts": mounts or {}}


def _fake(monkeypatch, bodies, ees, layers=None):
    """``bodies``: [(path, _Dev)]; ``ees``: [(name, frame or None)]."""
    from hirobot.loading import config as cfg_mod
    from hirobot.loading import tree

    monkeypatch.setattr(tree, "DeviceSpec", _Dev)
    root = SimpleNamespace(walk=lambda: list(bodies))
    monkeypatch.setattr(tree, "load_robot", lambda c: SimpleNamespace(root=root))
    monkeypatch.setattr(cfg_mod, "load_config", lambda c: {"layers": list(layers or [])})
    monkeypatch.setattr(S, "spec_end_effectors",
                        lambda c: [SimpleNamespace(name=n, frame=f) for n, f in ees])


def _layer(cfg):
    return [x for x in cfg["layers"] if x.get("type") == "mink_ik"][0]


def test_one_arm_frame_from_its_tool_mount(monkeypatch):
    _fake(monkeypatch, [("body", _Dev({"flange": {"link": "wrist_3_link"}}))], [("tcp", None)])
    cfg, why = S.ik_plan("x")
    assert why == "" and _layer(cfg)["frames"] == {"tcp": {"name": "wrist_3_link", "type": "body"}}


def test_two_bodies_one_layer_with_a_frame_per_arm(monkeypatch):
    _fake(monkeypatch,
          [("left/body", _Dev({"flange": {"link": "fr3_link7"}, "wrist_camera": {"link": "x"}})),
           ("right/body", _Dev({"flange": {"link": "wrist_3_link"}}))],
          [("left/ee", None), ("right/tcp", None)])
    cfg, why = S.ik_plan("x")
    assert why == ""
    assert len([x for x in cfg["layers"] if x.get("type") == "mink_ik"]) == 1
    assert _layer(cfg)["frames"] == {
        "left/ee": {"name": "left/fr3_link7", "type": "body"},
        "right/tcp": {"name": "right/wrist_3_link", "type": "body"}}


def test_end_effector_frames_are_used_as_they_are(monkeypatch):
    frame = SimpleNamespace(body="hand")
    _fake(monkeypatch, [("body", _Dev())], [("ee", frame)])
    cfg, why = S.ik_plan("x")
    assert why == "" and "frames" not in _layer(cfg)   # mink_ik reads the embodiment's frames


@pytest.mark.parametrize("bodies,ees,layers,expect", [
    ([("body", _Dev())], [("ee", None)], None, "no end effector has a frame"),
    ([("body", _Dev(mjcf=None))], [("ee", None)], None, "has no model MuJoCo loads"),
    ([("body", _Dev())], [], None, "no end effector"),
    ([], [("ee", None)], None, "no body"),
    ([("body", _Dev())], [("ee", None)], [{"type": "wbc"}], ""),
])
def test_why_not(monkeypatch, bodies, ees, layers, expect):
    _fake(monkeypatch, bodies, ees, layers)
    cfg, why = S.ik_plan("x")
    assert cfg is None and expect in why


def test_mount_frames_skip_a_body_with_two_tools():
    d = _Dev({"a": {"link": "l1"}, "b": {"link": "l2"}})
    assert S._mount_frames([("arm/body", d)], ["arm/ee"]) == {}


def test_a_layer_that_finds_no_combined_model_is_dropped(monkeypatch):
    """Two bodies, mink_ik built, but hiRobot gives it no MuJoCo model on connect: the
    robot is built again without the layer and ik_note says why."""
    built = []

    class Robot:
        def __init__(self, with_ik):
            self.with_ik = with_ik

        def connect(self):
            if self.with_ik:
                raise ValueError("mink_ik: give model: (...); the robot below is not a "
                                 "MuJoCo simulation")

        def disconnect(self):
            pass

    def build(cfg, mode, overrides, sim=None):
        built.append(cfg)
        return Robot(isinstance(cfg, dict))

    monkeypatch.setattr(S, "_build", build)
    s = S.Session.__new__(S.Session)
    s.config, s.overrides, s.agent, s.ik_note = "dual", None, True, ""
    s._walk_facts = lambda: None
    s._ik_sim = (None, True)
    s.robot = Robot(True)
    s._fallback = False
    s._connect_or_fall_back()
    assert s.ik_note == S.IK_NO_COMBINED_MODEL
    assert built == ["dual"] and s._ik_sim is None
