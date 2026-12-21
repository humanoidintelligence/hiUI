"""The live view of a hiBench run (hiui.bench.live), on a fake monitor in live.md's format."""

import json
import time

import pytest

from hiui.bench import live as benchlive
from fake_monitor import TINY_JPEG, FakeMonitor


@pytest.fixture
def sock(tmp_path):
    return str(tmp_path / "m.sock")


@pytest.fixture
def fast(monkeypatch):
    """Short timings: silence after 0.6 s, idle after 0.4 s, reconnect within 0.2 s."""
    monkeypatch.setattr(benchlive, "SILENCE_S", 0.6)
    monkeypatch.setattr(benchlive, "IDLE_S", 0.4)
    monkeypatch.setattr(benchlive, "BACKOFF", (0.05, 0.2))


def _until(fn, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.02)
    raise AssertionError("timed out")


def _status(c, want, timeout=5.0):
    try:
        return _until(lambda: c.snapshot() if c.snapshot()["status"] == want else None, timeout)
    except AssertionError:
        raise AssertionError(f"not {want}: {c.snapshot()}") from None


def _hello(c):
    """Connected: ``hello`` came (status ``live`` until IDLE_S passes with no data)."""
    return _until(lambda: c.snapshot() if c.snapshot()["hello"] else None)


def _client(path, alive=lambda: True):
    return benchlive.Client(path, alive=alive).start()


def test_parse_messages(sock, fast):
    mon = FakeMonitor(sock)
    c = _client(sock)
    try:
        _hello(c)
        mon.event("run_start", run_id="h:t", benchmark="reach", policy="idle", tasks=[0, 1],
                  meta={"host": "h"})
        mon.event("episode_start", task_id=1, trial=0, seed=7, instruction="reach <b>it</b>",
                  max_steps=50, max_wall_s=None)
        mon.send("state", robot="arm", step=3, refused=1, joint_pos={"j": 0.1},
                 unknown_field={"x": 1})
        mon.frame("front", TINY_JPEG, seq=4)
        mon.send("command", call="send_action", accepted=False, reason="envelope", step=3,
                 refused=2)
        st = _status(c, "live")
        st = _until(lambda: c.snapshot() if c.snapshot()["command"] else None)
        assert st["run"] == {"run_id": "h:t", "benchmark": "reach", "policy": "idle", "tasks": 2}
        assert st["episode"]["task_id"] == 1 and st["episode"]["seed"] == 7
        assert st["episode"]["instruction"] == "reach <b>it</b>"   # escaped by the page
        assert st["episode"]["max_steps"] == 50 and st["episode"]["max_wall_s"] is None
        assert st["state"]["step"] == 3 and st["state"]["refused"] == 2   # the command's count
        assert st["command"]["accepted"] is False and st["command"]["reason"] == "envelope"
        assert st["hello"]["version"] == 1
        assert [x["name"] for x in st["cameras"]] == ["front"]
        assert c.frame("front") == TINY_JPEG and c.frame("nope") is None
        mon.event("episode_end", record={"task_id": 1, "trial": 0, "seed": 7, "steps": 9,
                                         "success": True, "ended": "success", "wall_s": 1.5})
        mon.event("run_end", summary={"micro_success_rate": 0.5, "macro_success_rate": 2},
                  interrupted=False)
        st = _until(lambda: c.snapshot() if c.snapshot()["run_end"] else None)
        assert st["episodes"][0]["steps"] == 9 and st["episodes"][0]["success"] is True
        assert st["episode"]["ended"]["steps"] == 9
        assert st["run_end"] == {"interrupted": False, "micro": 0.5, "macro": None}   # 2: bad
    finally:
        c.close()
        mon.close()


def test_bad_values_are_dropped(sock, fast):
    mon = FakeMonitor(sock)
    c = _client(sock)
    try:
        _hello(c)
        mon.event("run_start", benchmark="", policy=None, tasks="x")   # empty is no name
        mon.event("episode_start", task_id="1", trial=True, seed=float("nan"),
                  instruction=["x"], max_steps=-3)
        mon.send("state", step=1e300, refused="2")
        mon.frame("png", b"\x89PNG....")                        # not a JPEG: dropped
        mon.send("frame", camera="b64", jpeg="not base64!!")    # bad base64: dropped
        mon.send("state", step=2, refused=0)
        _until(lambda: (c.snapshot()["state"] or {}).get("step") == 2)
        st = c.snapshot()
        assert st["run"] == {"run_id": None, "benchmark": None, "policy": None, "tasks": None}
        assert set(st["episode"].values()) == {None}
        assert st["cameras"] == []
    finally:
        c.close()
        mon.close()


def test_replay_on_connecting_mid_run(sock, fast):
    mon = FakeMonitor(sock)
    try:
        mon.event("run_start", benchmark="simple", policy="p", tasks=[0])
        mon.event("episode_start", task_id=0, trial=0, seed=0, instruction="a", max_steps=5)
        mon.event("episode_end", record={"task_id": 0, "trial": 0, "steps": 5, "success": False,
                                         "ended": "max_steps"})
        mon.event("episode_start", task_id=0, trial=1, seed=1, instruction="b", max_steps=5)
        c = _client(sock)   # connects now: hello, then run_start and the current episode_start
        try:
            st = _until(lambda: c.snapshot() if c.snapshot()["episode"] else None)
            assert st["run"]["benchmark"] == "simple"
            assert st["episode"]["trial"] == 1 and st["episode"]["ended"] is None
            assert st["episodes"] == []   # episode_end came before the replayed episode_start
        finally:
            c.close()
    finally:
        mon.close()


def test_only_heartbeats_is_idle_then_silence_is_down(sock, fast):
    mon = FakeMonitor(sock, heartbeat_s=0.1)
    c = _client(sock)
    try:
        assert _hello(c)["status"] == "live"   # not "idle" before IDLE_S has passed
        _status(c, "idle")
        mon.send("state", step=1, refused=0)
        _status(c, "live")
        # Heartbeats alone, for longer than IDLE_S and SILENCE_S: connected, nobody reading.
        time.sleep(0.9)
        assert c.snapshot()["status"] == "idle"
    finally:
        c.close()
        mon.close()
    mon = FakeMonitor(sock, heartbeat_s=None)   # no heartbeats: silence means lost
    c = _client(sock)
    try:
        _hello(c)
        st = _status(c, "down", 3)
        assert st["reason"] == "silent"
    finally:
        c.close()
        mon.close()


def test_full_monitor(sock, fast):
    mon = FakeMonitor(sock, max_clients=0)
    c = _client(sock)
    try:
        st = _status(c, "full")
        assert st["hello"] is None
        _until(lambda: mon.accepted >= 2)   # it keeps trying
        assert c.snapshot()["status"] == "full"   # no flicker to "connecting"
    finally:
        c.close()
        mon.close()


def test_line_too_long_disconnects(sock, fast, monkeypatch):
    monkeypatch.setattr(benchlive, "MAX_LINE", 1000)
    mon = FakeMonitor(sock)
    c = _client(sock)
    try:
        _hello(c)
        mon.raw(b'{"type": "state", "x": "' + b"a" * 5000)   # no newline yet
        st = _status(c, "down")
        assert st["reason"] == "line_too_long"
        # A line just under the cap is fine once connected again.
        _until(lambda: c.snapshot()["connects"] >= 2 and mon.clients)
        mon.raw(json.dumps({"type": "state", "step": 4, "pad": "a" * 900}).encode() + b"\n")
        _until(lambda: (c.snapshot()["state"] or {}).get("step") == 4)
    finally:
        c.close()
        mon.close()


def test_unknown_types_and_junk_are_ignored(sock, fast):
    mon = FakeMonitor(sock)
    c = _client(sock)
    try:
        _hello(c)
        mon.send("telemetry", step=99)
        mon.event("my_kind", step=99)
        mon.raw(b"not json\n[1, 2]\n\xff\xfe\n")
        mon.send("state", step=5, refused=0)
        _until(lambda: (c.snapshot()["state"] or {}).get("step") == 5)
        st = c.snapshot()
        assert st["status"] == "live" and st["run"] is None and st["episode"] is None
    finally:
        c.close()
        mon.close()


def test_nothing_before_hello_counts(sock, fast):
    mon = FakeMonitor(sock, hello=False)
    c = _client(sock)
    try:
        _until(lambda: mon.clients)
        mon.send("state", step=1, refused=0)
        time.sleep(0.2)
        st = c.snapshot()
        assert st["status"] == "connecting" and st["state"] is None
    finally:
        c.close()
        mon.close()


def test_reconnects_after_a_drop_and_waits_for_the_socket(sock, fast):
    c = _client(sock)
    try:
        assert _status(c, "waiting")["connects"] == 0   # hibench has not opened it yet
        mon = FakeMonitor(sock)
        _hello(c)
        mon.event("run_start", benchmark="reach")
        _until(lambda: c.snapshot()["run"])
        mon.drop_clients()
        _until(lambda: c.snapshot()["connects"] >= 2 and c.snapshot()["hello"])
        assert c.snapshot()["run"]["benchmark"] == "reach"   # replayed after the reconnect
        mon.close()   # socket file gone, run still going: keep waiting
        _status(c, "down")
        assert c.running
    finally:
        c.close()
    assert not c.running


def test_stops_when_the_run_is_over(sock, fast):
    mon = FakeMonitor(sock)
    c = _client(sock)
    try:
        _hello(c)
        mon.event("run_end", summary=None, interrupted=True)
        _until(lambda: c.snapshot()["run_end"])
        mon.close()
        _status(c, "ended")
        _until(lambda: not c.running)
        assert c.snapshot()["run_end"]["interrupted"] is True
    finally:
        c.close()


def test_run_ended_without_a_socket_is_unavailable(sock, fast):
    alive = [True]
    c = _client(sock, alive=lambda: alive[0])
    try:
        _status(c, "waiting")
        alive[0] = False   # e.g. hibench could not open the monitor: no hirobot[live]
        st = _status(c, "unavailable")
        assert st["reason"] == "no_socket"
        _until(lambda: not c.running)
    finally:
        c.close()


# ----------------------------------------------------------------- through the server


def test_server_shows_the_run_started_here(tmp_path, monkeypatch, fast):
    """A run started from the page with --monitor: /api/bench/live follows it to its end."""
    from fastapi.testclient import TestClient

    from hiui.bench import run as benchrun
    from hiui.server import create_app
    from test_benchrun import _wrapper

    _wrapper(tmp_path / "bin" / "hibench")
    monkeypatch.setenv("HIUI_HIBENCH", str(tmp_path / "bin" / "hibench"))
    monkeypatch.setenv("FAKE_HIBENCH_DIR", str(tmp_path))
    monkeypatch.setenv("FAKE_HIBENCH_MONITOR", "1")
    monkeypatch.setenv("FAKE_HIBENCH_LIVE", "1")
    monkeypatch.setenv("FAKE_HIBENCH_LIVE_STEPS", "8")
    monkeypatch.setenv("FAKE_HIBENCH_LIVE_FRAMES", "0")
    lc = benchrun.Launcher(tmp_path / "results", live_dir=tmp_path / "live")
    app = create_app(launcher=lc)
    c = TestClient(app)
    assert c.get("/api/bench/live").json() == {"status": "none"}
    lc.start({"suite": "reach", "policy": "idle"})
    try:
        # The client starts with the run, before any page asks (no early events missed).
        assert app.state.bench_live._client is not None
        st = _until(lambda: (lambda j: j if j["episode"] else None)(c.get("/api/bench/live").json()))
        assert st["run"]["benchmark"] == "reach" and st["run_id"].startswith("ui/")
        st = _until(lambda: (lambda j: j if j["status"] == "ended" else None)(
            c.get("/api/bench/live").json()), 15)
        assert [(e["task_id"], e["trial"]) for e in st["episodes"]] == [(0, 1), (0, 0)]
        assert st["run_end"]["interrupted"] is False
        assert c.get("/api/bench/live/frames/front").status_code == 404
    finally:
        app.state.bench_live.close()
        lc.close(0.5)


def test_server_frame_is_the_monitors_jpeg(tmp_path, sock, fast):
    from fastapi.testclient import TestClient

    from hiui.server import create_app

    class FakeLauncher:   # what Watcher reads: the run and its monitor path
        def status(self):
            return {"run": {"id": "ui/x", "monitor": sock, "state": "running"}, "log": []}

    mon = FakeMonitor(sock)
    app = create_app(launcher=FakeLauncher())
    c = TestClient(app)
    try:
        assert c.get("/api/bench/live").json()["status"] in ("waiting", "connecting", "live")
        _until(lambda: mon.clients)
        mon.frame("front", TINY_JPEG)
        _until(lambda: c.get("/api/bench/live").json()["cameras"])
        r = c.get("/api/bench/live/frames/front")
        assert r.status_code == 200 and r.content == TINY_JPEG
        assert r.headers["content-type"] == "image/jpeg"
        assert r.headers["x-content-type-options"] == "nosniff"
    finally:
        app.state.bench_live.close()
        mon.close()


def test_server_without_monitor_says_unavailable(tmp_path):
    from fastapi.testclient import TestClient

    from hiui.server import create_app

    class FakeLauncher:
        def status(self):
            return {"run": {"id": "ui/x", "monitor": None, "state": "running"}, "log": []}

    st = TestClient(create_app(launcher=FakeLauncher())).get("/api/bench/live").json()
    assert st == {"status": "unavailable", "reason": "no_monitor", "run_id": "ui/x"}


def test_live_needs_a_login_with_accounts(tmp_path):
    from fastapi.testclient import TestClient

    from hiui.auth import UserStore
    from hiui.server import create_app

    app = create_app(users=UserStore(tmp_path / "users.json"))
    c = TestClient(app)
    assert c.get("/api/bench/live").status_code == 401
    assert c.get("/api/bench/live/frames/front").status_code == 401


def test_scene_events(sock, fast):
    mon = FakeMonitor(sock)
    c = _client(sock)
    try:
        _hello(c)
        xml = "<mujoco><worldbody/></mujoco>"
        mon.event("episode_start", task_id=0, trial=0, seed=0)
        # A state before any scene, a bad scene: nothing.
        mon.event("scene_state", qpos=[0.0, 1.0])
        mon.event("scene", task_id=0, trial=0, format="urdf", xml=xml, nq=2)
        mon.event("scene", task_id=0, trial=0, format="mjcf", xml=xml, nq=-1)
        mon.send("state", robot="arm", step=0)
        _until(lambda: c.snapshot()["state"])
        assert c.snapshot()["scene"] is None and c.scene_qpos() is None
        mon.event("scene", task_id=0, trial=0, format="mjcf", xml=xml, nq=2)
        st = _until(lambda: c.snapshot()["scene"])
        assert st == {"n": 1, "nq": 2, "task_id": 0, "trial": 0}
        assert c.scene()["xml"] == xml
        # qpos of another length or with junk is dropped; a good one is kept.
        mon.event("scene_state", qpos=[0.0, 1.0, 2.0])
        mon.event("scene_state", qpos=[0.0, "x"])
        mon.event("scene_state", qpos=[0.5, 1.5])
        assert _until(c.scene_qpos) == [0.5, 1.5]
        # The same world again (a reset): the same scene, its qpos kept.
        mon.event("scene", task_id=0, trial=1, format="mjcf", xml=xml, nq=2)
        mon.send("state", robot="arm", step=1)
        _until(lambda: c.snapshot()["state"]["step"] == 1)
        assert c.snapshot()["scene"]["n"] == 1 and c.scene_qpos() == [0.5, 1.5]
        # Another world: a new number, no qpos until its own.
        mon.event("scene", task_id=1, trial=0, format="mjcf", xml=xml.replace("/>", "></worldbody>"), nq=3)
        _until(lambda: c.snapshot()["scene"]["n"] == 2)
        assert c.scene_qpos() is None
    finally:
        c.close()
        mon.close()
