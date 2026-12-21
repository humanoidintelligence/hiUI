"""Depth images: false colour, no-reading pixels, the readout, and the depth API on the toy body."""

import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from hiui.robot import depth
from hiui.server import create_app

cv2 = pytest.importorskip("cv2")


def _wait(pred, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_no_reading_is_zero_nan_inf_and_the_d435i_65_m():
    d = np.array([[0.0, np.nan, np.inf, -np.inf, 65.535, 65.0, -1.0, 1.0]], dtype=np.float32)
    assert depth.valid_mask(d).tolist() == [[False] * 7 + [True]]


def test_colorize_scale_ends_and_black_for_no_reading():
    d = np.array([[0.1, 0.2, 5.0, 9.0, 0.0, 65.535, np.nan]], dtype=np.float32)
    bgr = depth.colorize(d, 0.2, 5.0)
    assert bgr.shape == (1, 7, 3) and bgr.dtype == np.uint8
    turbo = cv2.applyColorMap(np.array([[0, 255]], dtype=np.uint8), cv2.COLORMAP_TURBO)[0]
    # Nearer than near is drawn as near, farther than far as far.
    assert (bgr[0, 0] == turbo[0]).all() and (bgr[0, 1] == turbo[0]).all()
    assert (bgr[0, 2] == turbo[1]).all() and (bgr[0, 3] == turbo[1]).all()
    assert (bgr[0, 4:] == 0).all()


def test_stats_leave_out_no_reading():
    d = np.zeros((8, 8), dtype=np.float32)
    d[0, 0], d[0, 4], d[4, 0] = 0.5, 3.0, 65.535
    s = depth.stats(d)  # read on every 4th pixel: (0,0) (0,4) (4,0) (4,4)
    assert s == {"min": 0.5, "max": 3.0, "valid": 0.5}
    assert depth.stats(None)["min"] is None
    assert depth.stats(np.zeros((4, 4), np.float32)) == {"min": None, "max": None, "valid": 0.0}


def _client(depths):
    """The toy G1 whose observations carry ``depths()`` (camera name -> HxW metres)."""
    from hirobot import make_robot

    from hiui.robot.session import Session

    def factory(config, mode, overrides):
        robot = make_robot(config)
        inner = robot.get_observation

        def observe():
            obs = inner()
            obs.depth = {**obs.depth, **depths()}
            return obs
        robot.get_observation = observe
        return robot
    return TestClient(create_app(session_factory=lambda c, m, o: Session(
        c, m, o, robot_factory=factory)))


def _first_jpeg(c, url):
    """The first JPEG of an MJPEG stream; ends the session after a second to end the stream.

    Starlette's TestClient before 1.0 returns a response only once the app has sent all of
    it, and the stream runs until the session goes away.
    """
    import threading

    end = threading.Timer(1.0, lambda: c.delete("/api/session"))
    end.start()
    try:
        return _jpeg_in(c, url)
    finally:
        end.join()


def _jpeg_in(c, url):
    with c.stream("GET", url) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("multipart/x-mixed-replace")
        buf = b""
        for chunk in r.iter_bytes():
            buf += chunk
            a = buf.find(b"\xff\xd8")
            b = buf.find(b"\xff\xd9", a + 2)
            if a >= 0 and b > a:
                return cv2.imdecode(np.frombuffer(buf[a:b + 2], np.uint8), cv2.IMREAD_COLOR)
    raise AssertionError("no JPEG in the stream")


def test_a_camera_without_depth_answers_204_and_is_not_listed():
    with _client(dict) as c:
        info = c.post("/api/session", json={"config": "unitree_g1", "mode": "sim"}).json()
        # The plain G1's head camera is declared colour-only.
        assert info["depth_cameras"] == [] and info["cameras_with_depth"] == []
        r = c.get("/api/cameras/head/depth.mjpg")
        assert r.status_code == 204 and r.content == b""
        assert c.get("/api/cameras/head/depth").status_code == 404
        c.delete("/api/session")


def test_depth_stream_is_false_colour_scaled_like_the_colour_view():
    d = np.full((1080, 1920), 2.0, dtype=np.float32)
    d[:, :960] = 0.0  # the left half has no reading
    with _client(lambda: {"head": d}) as c:
        c.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
        assert _wait(lambda: c.get("/api/session").json()["cameras_with_depth"] == ["head"])
        assert c.get("/api/cameras/head/depth.mjpg", params={"near": 3, "far": 1}).status_code == 400
        s = c.get("/api/cameras/head/depth").json()
        assert s["min"] == s["max"] == 2.0 and s["valid"] == 0.5
        assert (s["near"], s["far"]) == (depth.NEAR, depth.FAR)
        img = _first_jpeg(c, "/api/cameras/head/depth.mjpg")  # ends the session
        assert img.shape == (360, 640, 3)  # 1920 wide is shown 640 wide, like the colour view
        assert img[:, :300].max() < 30      # no reading: black (JPEG blur aside)
        assert img[:, 340:].mean() > 60     # 2 m: a colour
