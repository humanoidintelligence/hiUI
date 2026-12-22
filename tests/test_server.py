"""The API on hiRobot's toy body: connect, take control, move a joint, stop."""

import time

import pytest
from fastapi.testclient import TestClient

from hiui.server import create_app


@pytest.fixture
def client():
    with TestClient(create_app()) as c:
        yield c
        c.delete("/api/session")


def _wait(pred, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_configs_lists_robots(client):
    names = [c["name"] for c in client.get("/api/configs").json()]
    assert "unitree_g1" in names


def test_sim_session_moves_a_joint_at_limited_speed(client):
    r = client.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
    assert r.status_code == 200, r.text
    app = client.app
    s = app.state.sessions["session"]
    assert s.has_control
    i = s.joint_names.index("left_elbow")
    start = s.snapshot()["sent"][i]
    assert client.post("/api/targets", json={"targets": {"left_elbow": start + 1.0}}).status_code == 200
    time.sleep(0.5)
    sent = s.snapshot()["sent"][i]
    # 0.5 rad/s for about 0.5 s: well short of the 1 rad step.
    assert 0.05 < sent - start < 0.5


def test_unknown_joint_and_no_control(client):
    client.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
    assert client.post("/api/targets", json={"targets": {"nope": 0}}).status_code == 400
    client.post("/api/release")
    assert client.post("/api/targets", json={"targets": {"left_elbow": 0}}).status_code == 403


def test_estop_then_reset(client):
    client.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
    assert client.post("/api/estop").json() == {"estopped": True}
    assert client.post("/api/targets", json={"targets": {"left_elbow": 0}}).status_code == 403
    assert client.post("/api/reset").status_code == 200
    s = client.app.state.sessions["session"]
    assert _wait(lambda: not s.estopped and s.has_control)


def _client_with(factory):
    from hiui.robot.session import Session

    return TestClient(create_app(session_factory=lambda c, m, o: Session(
        c, m, o, robot_factory=factory)))


def _toy_with_images(images):
    """A toy-body factory whose observations carry ``images()`` (camera name -> array)."""
    from hirobot import make_robot

    def factory(config, mode, overrides):
        robot = make_robot(config)
        inner = robot.get_observation

        def observe():
            obs = inner()
            obs.images = {**obs.images, **images()}
            return obs
        robot.get_observation = observe
        return robot
    return factory


def test_cameras_without_frames_are_reported_and_not_streamed():
    # The toy body's stand-in cameras deliver nothing: listed in cameras, not in
    # cameras_with_frames, and their MJPEG URL answers 204 instead of an endless empty stream.
    with _client_with(_toy_with_images(dict)) as c:
        info = c.post("/api/session", json={"config": "agibot_g1", "mode": "sim"}).json()
        assert info["cameras"] and info["cameras_with_frames"] == []
        assert c.get("/api/session").json()["cameras_with_frames"] == []
        for cam in info["cameras"] + ["no_such_camera"]:
            r = c.get(f"/api/cameras/{cam}.mjpg")
            assert r.status_code == 204 and r.content == b""
        c.delete("/api/session")


def test_a_camera_that_gave_one_frame_stays_reported():
    import numpy as np

    frames = {"head": np.zeros((4, 4, 3), dtype=np.uint8)}
    with _client_with(_toy_with_images(lambda: dict(frames))) as c:
        c.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
        s = c.app.state.sessions["session"]
        assert _wait(lambda: c.get("/api/session").json()["cameras_with_frames"] == ["head"])
        assert s.camera_seen("head") and not s.camera_seen("left_wrist")
        frames.clear()  # it stops delivering: it still has had a frame
        time.sleep(0.1)
        assert c.get("/api/session").json()["cameras_with_frames"] == ["head"]
        assert c.get("/api/cameras/left_wrist.mjpg").status_code == 204
        c.delete("/api/session")


def test_configs_feature_one_per_kind(client):
    """The picker shows one config per kind by default; each featured one hiRobot ships is
    listed and loads (the dual PiPER and the Go2 come with later hiRobot versions)."""
    from hirobot import available_configs

    from hiui import presets
    from hiui.server import featured_configs

    p = presets.load()
    FEATURED = {n: e["featured"] for n, e in p["configs"].items() if e.get("featured")}
    DEFAULT_MOTION = {n: e["default_motion"] for n, e in p["configs"].items()
                      if e.get("default_motion")}
    shipped = {n.split("/", 1)[1] for n in available_configs("robots")}
    listed = {c["name"]: c for c in client.get("/api/configs").json()}
    feat = featured_configs(shipped)
    want = [n for n in FEATURED if n in feat]
    assert "pollen_microduck_mujoco" in want
    assert len(set(feat.values())) == len(feat)   # one per category
    for name in want:
        assert name in listed, name
        assert listed[name]["featured"] == FEATURED[name] and "error" not in listed[name]
    assert [n for n in listed if listed[n]["featured"]] == want
    # The robot dog comes right after the humanoid, not last (user 2026-12-20).
    cats = list(FEATURED.values())
    assert cats.index("dog") == max(i for i, c in enumerate(cats) if c == "humanoid") + 1
    # A walking featured robot connects with its motion control when hiWBC has it.
    for name in want:
        dm = listed[name]["default_motion"]
        assert dm is None or (dm == DEFAULT_MOTION[name] and dm in listed[name]["motion"])
    if "pollen_microduck_loco" in listed["pollen_microduck_mujoco"]["motion"]:
        assert listed["pollen_microduck_mujoco"]["default_motion"] == "pollen_microduck_loco"
    assert listed["franka_fr3_droid"]["default_motion"] is None


def test_featured_takes_the_ik_config_when_hirobot_ships_it():
    """hiRobot 285be70 adds franka_fr3_hand_mujoco_ik and agilex_piper_dual_mujoco_ik: the
    picker features those; an older hiRobot features franka_fr3_droid and the dual PiPER."""
    from hiui.server import featured_configs

    old = {"franka_fr3_droid", "agilex_piper_dual_mujoco", "pollen_microduck_mujoco"}
    assert featured_configs(old) == {"franka_fr3_droid": "arm",
                                     "agilex_piper_dual_mujoco": "bimanual",
                                     "pollen_microduck_mujoco": "toy"}
    new = old | {"franka_fr3_hand_mujoco_ik", "agilex_piper_dual_mujoco_ik"}
    got = featured_configs(new)
    assert got["franka_fr3_hand_mujoco_ik"] == "arm" and "franka_fr3_droid" not in got
    assert got["agilex_piper_dual_mujoco_ik"] == "bimanual"
    assert "agilex_piper_dual_mujoco" not in got


def test_configs_group_puts_the_go2_under_robot_dog(client):
    """``group`` is hiRobot's kind, except a quadruped (hiRobot calls it humanoid) is ``dog``,
    so the picker's "Robot dog" filter lists it and "Humanoid" does not."""
    from hiui.server import picker_group

    assert picker_group("unitree-go2", "humanoid") == "dog"
    assert picker_group("unitree-g1", "humanoid") == "humanoid"
    assert picker_group("franka-fr3", "arm") == "arm"
    listed = client.get("/api/configs").json()
    for c in listed:
        if "error" not in c:
            assert c["group"] == ("dog" if c["robot"] == "unitree-go2" else c["kind"]), c["name"]


def test_a_featured_dog_and_its_motion_control_are_listed(client, tmp_path, monkeypatch):
    """The Go2 is on the picker as ``dog`` with ``unitree_go2_loco`` as its default motion
    control once hiRobot / hiWBC ship them; a fake pair here (the duck's files renamed)."""
    import hiui.server as srv
    from hirobot import available_configs

    if "robots/pollen_microduck_mujoco" not in available_configs("robots"):
        pytest.skip("hiRobot without the duck config")
    refs = dict(srv._picker_refs())
    loco = [o for o in srv._motion_index().get("pollen_microduck_mujoco", ())
            if o["id"] == "pollen_microduck_loco"]
    if not loco:
        pytest.skip("hiWBC without pollen_microduck_loco")
    refs.setdefault("unitree_go2_mujoco", refs["pollen_microduck_mujoco"])
    index = dict(srv._motion_index())
    index["unitree_go2_mujoco"] = [dict(loco[0], id="unitree_go2_loco")]
    monkeypatch.setattr(srv, "_picker_refs", lambda: tuple(refs.items()))
    monkeypatch.setattr(srv, "_motion_index", lambda: index)
    listed = {c["name"]: c for c in client.get("/api/configs").json()}
    dog = listed["unitree_go2_mujoco"]
    assert dog["featured"] == "dog" and dog["default_motion"] == "unitree_go2_loco"
    # Featured order, as in FEATURED: the dog right after the humanoid, the toy duck after it
    # (user 2026-12-20: not last).
    featured = [n for n in listed if listed[n]["featured"]]
    i = featured.index("unitree_go2_mujoco")
    assert listed[featured[i - 1]]["featured"] == "humanoid"
    assert featured[i + 1] == "pollen_microduck_mujoco"
    # Without its motion control (hiWBC not there yet): listed, no default.
    index["unitree_go2_mujoco"] = []
    dog = {c["name"]: c for c in client.get("/api/configs").json()}["unitree_go2_mujoco"]
    assert dog["featured"] == "dog" and dog["default_motion"] is None
