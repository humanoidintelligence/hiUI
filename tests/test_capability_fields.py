"""Optional capability fields a newer hiRobot may declare: ``Joint.group``, ``Camera.role`` and the ``quadruped`` kind. hiUI passes them on when the robot
has them and falls back to its own guesses when it does not (hiRobot 0.0.19 has none of them).

The fields are put on hiRobot's models with ``model_copy(update=...)``, which sets attributes the model
does not define, as a newer hiRobot would."""
import time

from hirobot import make_robot

from hiui.agent.actions import capabilities
from hiui.agent.bench import BenchAgentRunner
from hiui.robot.session import Session
from hiui.server import picker_group


def _session(update=None, config="unitree_g1"):
    """A toy-body session; ``update(embodiment) -> embodiment`` adds the new fields."""
    def factory(c, m, o):
        robot = make_robot(c)
        if update:
            # ``embodiment`` is a read-only property: a subclass of this robot's class overrides it.
            emb = update(robot.embodiment)
            robot.__class__ = type(type(robot).__name__, (type(robot),),
                                   {"embodiment": property(lambda self: emb)})
        return robot
    s = Session(config, "sim", {}, robot_factory=factory)
    s.start()
    end = time.monotonic() + 10
    while s.snapshot().get("t") is None and time.monotonic() < end:
        time.sleep(0.05)
    return s


def _declare(emb):
    joints = [j.model_copy(update={"group": "left_leg" if j.name.startswith("left_") else "waist"})
              for j in emb.joints]
    cams = [c.model_copy(update={"role": "head"}) for c in emb.cameras]
    return emb.model_copy(update={"joints": joints, "cameras": cams})


def _undeclare(emb):
    """No group and no role, as on hiRobot 0.0.19 (a newer hiRobot fills them for the G1)."""
    joints = [j.model_copy(update={"group": None}) for j in emb.joints]
    cams = [c.model_copy(update={"role": None}) for c in emb.cameras]
    return emb.model_copy(update={"joints": joints, "cameras": cams})


def test_describe_without_the_fields_has_no_group_and_no_role():
    s = _session(_undeclare)
    try:
        d = s.describe()
    finally:
        s.close()
    assert d["joints"] and all("group" not in j for j in d["joints"])
    assert d["cameras_info"] == [{"name": c, "role": None} for c in d["cameras"]]


def test_describe_passes_declared_group_and_role_on():
    s = _session(_declare)
    try:
        d = s.describe()
    finally:
        s.close()
    groups = {j["name"]: j.get("group") for j in d["joints"]}
    assert groups["left_elbow"] == "left_leg" and groups["right_elbow"] == "waist"
    assert d["cameras_info"] == [{"name": "head", "role": "head"}]


def test_empty_or_odd_values_count_as_not_declared():
    def odd(emb):
        joints = [j.model_copy(update={"group": ""}) for j in emb.joints]
        cams = [c.model_copy(update={"role": 3}) for c in emb.cameras]
        return emb.model_copy(update={"joints": joints, "cameras": cams})
    s = _session(odd)
    try:
        d = s.describe()
    finally:
        s.close()
    assert all("group" not in j for j in d["joints"])
    assert all(c["role"] is None for c in d["cameras_info"])


def test_capabilities_are_the_same_with_and_without_the_fields():
    # The agent's buttons come from what the robot can do, not from the labels.
    a, b = _session(_undeclare), _session(_declare)
    try:
        assert capabilities(a) == capabilities(b)
    finally:
        a.close()
        b.close()


def test_picker_group_quadruped_kind_and_robot_id_fallback():
    assert picker_group("some-new-dog", "quadruped") == "dog"
    assert picker_group("unitree-go2", "humanoid") == "dog"      # older hiRobot: Go2 says humanoid
    assert picker_group("unitree-g1", "humanoid") == "humanoid"
    assert picker_group("franka-fr3", "arm") == "arm"


class _Ep:
    def __init__(self, kind, joints=True):
        self.desc = {"kind": kind, "action_modes": ["base_velocity"],
                     "joints": [{"name": "j"}] if joints else []}
        self.tools = {"send_actions"}


def _sideways(ep):
    groups = BenchAgentRunner._base_groups(ep)
    keys = {b["label"]["key"] for g in groups for b in g["buttons"]}
    return any(k in keys for k in ("agent.btn.left", "agent.btn.right"))


def test_bench_sideways_buttons_by_kind():
    assert _sideways(_Ep("humanoid"))
    assert _sideways(_Ep("quadruped"))
    assert not _sideways(_Ep("arm"))
    assert not _sideways(_Ep("humanoid", joints=False))    # a point agent (VLN-CE)


def test_every_documented_group_has_a_label_and_a_place():
    # hiRobot's documented Joint.group values (2026-12-22, hirobot 0.0.20): each has zh / en
    # labels and a rank in GROUP_ORDER (an unknown one still shows, under its own name).
    import re
    from pathlib import Path
    web = Path(__file__).resolve().parents[1] / "src" / "hiui" / "web"
    app, i18n = (web / "app.js").read_text(), (web / "i18n.js").read_text()
    order = re.search(r"const GROUP_ORDER = \[(.*?)\];", app, re.S).group(1)
    for g in ("left_arm right_arm arm left_leg right_leg front_left_leg front_right_leg "
              "rear_left_leg rear_right_leg waist head left_hand right_hand hand gripper wheel").split():
        assert i18n.count(f'"group.{g}":') == 2, g
        assert f'"{g.replace("_", " ")}"' in order, g
