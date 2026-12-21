"""Camera frames on the WebSocket: the views a page asks for, as binary messages.

The page takes all its camera views on /api/stream instead of one MJPEG URL each: a browser
keeps about six HTTP/1.1 connections per host, and six camera streams left none for the 3D
view's three.js (the model never loaded).
"""

import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from hiui.server import create_app

cv2 = pytest.importorskip("cv2")


def _client():
    """The toy G1 whose observations carry a head image (1920 wide) and a head depth image."""
    from hirobot import make_robot

    from hiui.robot.session import Session

    rgb = np.zeros((1080, 1920, 3), dtype=np.uint8)
    rgb[..., 0] = 255  # red
    d = np.full((1080, 1920), 2.0, dtype=np.float32)

    def factory(config, mode, overrides):
        robot = make_robot(config)
        inner = robot.get_observation

        def observe():
            obs = inner()
            obs.images = {**obs.images, "head": rgb.copy()}
            obs.depth = {**obs.depth, "head": d.copy()}
            return obs
        robot.get_observation = observe
        return robot
    return TestClient(create_app(session_factory=lambda c, m, o: Session(
        c, m, o, robot_factory=factory)))


def _frames(ws, n):
    """The next ``n`` camera frames on ``ws``: (view, decoded image) pairs."""
    out = []
    while len(out) < n:
        m = ws.receive()
        if m.get("bytes") is None:
            continue  # obs / status / idle
        b = m["bytes"]
        k = b[0]
        img = cv2.imdecode(np.frombuffer(b[1 + k:], np.uint8), cv2.IMREAD_COLOR)
        out.append((b[1:1 + k].decode(), img))
    return out


def test_frames_come_for_the_views_asked_for_and_stop_when_none_are():
    with _client() as c:
        c.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
        with c.websocket_connect("/api/stream") as ws:
            ws.send_text(json.dumps({"type": "cameras", "views": ["head"]}))
            got = _frames(ws, 3)
            assert {v for v, _ in got} == {"head"}
            img = got[0][1]
            assert img.shape == (360, 640, 3)  # scaled to CAMERA_WIDTH, like the MJPEG URL
            assert img[..., 2].mean() > 200 and img[..., 0].mean() < 50  # red (BGR)

            ws.send_text(json.dumps({"type": "cameras", "views": ["depth:head", "no_such"]}))
            views = {v for v, _ in _frames(ws, 6)[3:]}  # a head frame may be in flight
            assert views == {"depth:head"}

            ws.send_text(json.dumps({"type": "cameras", "views": []}))
            _frames_until_none(ws)
        c.delete("/api/session")


def _frames_until_none(ws, text_msgs=40):
    """After asking for no views: a frame already sent may come; then only JSON for a while."""
    quiet = 0
    while quiet < text_msgs:
        m = ws.receive()
        if m.get("bytes") is not None:
            assert quiet < 5, "frames went on after the page asked for none"
        else:
            quiet += 1


def test_bad_camera_messages_are_ignored():
    with _client() as c:
        c.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
        with c.websocket_connect("/api/stream") as ws:
            for bad in ("not json", json.dumps([1]), json.dumps({"type": "cameras", "views": 3}),
                        json.dumps({"type": "cameras", "views": [7, "x" * 300]})):
                ws.send_text(bad)
            ws.send_text(json.dumps({"type": "cameras", "views": ["head"]}))
            assert _frames(ws, 1)[0][0] == "head"
        c.delete("/api/session")
