"""Starting and stopping ``hibench run`` from the Bench page (hiui.bench.run), on a fake hibench."""

import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hiui.bench import run as benchrun
from hiui.auth import UserStore
from hiui.server import create_app

FAKE = Path(__file__).with_name("fake_hibench.py")


def _wrapper(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """A ``hibench`` command and one built suite environment (``reach2``)."""
    _wrapper(tmp_path / "bin" / "hibench")
    _wrapper(tmp_path / "env_reach2" / "bin" / "python")
    meta = tmp_path / "env_reach2" / "conda-meta"
    meta.mkdir()
    (meta / "state").write_text(json.dumps({"env_vars": {"MUJOCO_GL": "egl"}}))
    monkeypatch.setenv("FAKE_HIBENCH_DIR", str(tmp_path))
    monkeypatch.setenv("HIUI_HIBENCH", str(tmp_path / "bin" / "hibench"))
    return tmp_path


def _launcher(fake, live=True):
    return benchrun.Launcher(fake / "results", live_dir=fake / "live" if live else None)


def _wait(lc, state="ended", timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        st = lc.status()
        if st["run"] and st["run"]["state"] == state:
            return st
        time.sleep(0.05)
    raise AssertionError(f"run not {state}: {lc.status()}")


def test_suites_from_setup_report_and_list(fake):
    info = _launcher(fake).suites()
    assert info["available"]
    by = {s["name"]: s for s in info["suites"]}
    assert by["reach2"]["checked"] and by["reach2"]["python"].endswith("env_reach2/bin/python")
    # A manifest suite whose environment is not built cannot run, and says why.
    assert by["libero"]["python"] is None and "hibench install libero" in by["libero"]["why"]
    # A suite with no manifest runs with the hibench that was found, unchecked.
    assert by["reach"] == {"name": "reach", "checked": False, "ready": None, "prefix": None,
                           "python": None, "why": "", "missing": []}


def test_no_hibench(monkeypatch, tmp_path):
    monkeypatch.setenv("HIUI_HIBENCH", str(tmp_path / "nope"))
    lc = benchrun.Launcher(tmp_path)
    assert not lc.suites()["available"]
    with pytest.raises(benchrun.LaunchError) as e:
        lc.start({"suite": "reach", "policy": "idle"})
    assert e.value.code == "bench_unavailable"


def test_run_uses_suite_python_and_env(fake):
    lc = _launcher(fake)
    lc.start({"suite": "reach2", "policy": "idle", "trials": 2, "tasks": "0",
              "options": {"seed_offset": 3}, "policy_options": {"wait_s": 5}})
    st = _wait(lc)
    assert st["run"]["returncode"] == 0 and "done" in st["log"]
    called = json.loads((fake / "argv.json").read_text())
    argv = called["argv"]
    assert argv[:3] == ["reach2", "--policy", "idle"]
    assert argv[argv.index("--trials") + 1] == "2" and argv[argv.index("--tasks") + 1] == "0"
    assert "seed_offset=3" in argv and "wait_s=5" in argv
    assert called["MUJOCO_GL"] == "egl"   # the environment's conda vars
    # No --monitor: this hibench does not take it.
    assert "--monitor" not in argv and st["run"]["monitor"] is None
    out = Path(argv[argv.index("--out") + 1])
    assert out.parent == fake / "results" / "ui" and out.is_file()
    assert st["run"]["id"] == "ui/" + out.stem


def test_unchecked_suite_runs_with_found_hibench(fake):
    lc = _launcher(fake)
    lc.start({"suite": "reach", "policy": "idle"})
    st = _wait(lc)
    assert st["run"]["argv"][0] == str(fake / "bin" / "hibench") and not st["run"]["checked"]


def test_monitor_socket_when_supported(fake, monkeypatch):
    monkeypatch.setenv("FAKE_HIBENCH_MONITOR", "1")
    lc = _launcher(fake)
    lc.start({"suite": "reach2", "policy": "idle"})
    st = _wait(lc)
    path = st["run"]["monitor"]
    assert path and Path(path).parent == fake / "live" and path.endswith(".sock")
    assert st["run"]["argv"][-2:] == ["--monitor", path]
    assert len(os.fsencode(path)) <= benchrun.SOCK_MAX


def test_monitor_socket_moves_to_a_short_folder_when_hiui_home_is_long(fake, monkeypatch,
                                                                         tmp_path):
    """A long $HIUI_HOME (the default ~/.cache/hiui/bench/live can be) still gets a live view."""
    monkeypatch.setenv("FAKE_HIBENCH_MONITOR", "1")
    short = Path(tempfile.mkdtemp(prefix="hr", dir="/tmp"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short))
    deep = tmp_path / ("x" * 60) / ("y" * 60) / "live"
    lc = benchrun.Launcher(fake / "results", live_dir=deep)
    lc.start({"suite": "reach2", "policy": "idle"})
    st = _wait(lc)
    path = st["run"]["monitor"]
    assert path and Path(path).parent == short / "hiui-bench"
    assert len(os.fsencode(path)) <= benchrun.SOCK_MAX and not st["run"]["no_monitor"]
    assert os.stat(short / "hiui-bench").st_mode & 0o777 == 0o700


def test_socket_dir_skips_a_folder_someone_else_could_use(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    (tmp_path / "hiui-bench").mkdir(mode=0o755)
    os.chmod(tmp_path / "hiui-bench", 0o755)
    monkeypatch.setattr(benchrun.tempfile, "gettempdir", lambda: str(tmp_path / "t"))
    deep = tmp_path / ("x" * 120)
    got = benchrun.socket_dir(deep, 14)
    assert got != tmp_path / "hiui-bench"
    if got is not None:
        assert got == tmp_path / "t" / f"hiui-{os.getuid()}"


def test_no_short_folder_says_why(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_HIBENCH_MONITOR", "1")
    monkeypatch.setattr(benchrun, "socket_dir", lambda d, n: None)
    lc = _launcher(fake)
    lc.start({"suite": "reach2", "policy": "idle"})
    st = _wait(lc)
    assert st["run"]["monitor"] is None and "--monitor" not in st["run"]["argv"]
    assert "no live view" in st["run"]["no_monitor"]
    assert any(line.startswith("hiui: no live view") for line in st["log"])


@pytest.mark.parametrize("req, code", [
    ({"suite": "nope", "policy": "idle"}, "bench_no_suite"),
    ({"suite": "../x", "policy": "idle"}, "bench_bad_field"),
    ({"suite": "libero", "policy": "idle"}, "bench_env_missing"),
    ({"suite": "reach2", "policy": "rel/p.py:P"}, "bench_policy_path"),
    ({"suite": "reach2", "policy": "/no/such/p.py:P"}, "bench_policy_missing"),
    ({"suite": "reach2", "policy": "idle; rm -rf /"}, "bench_bad_field"),
    ({"suite": "reach2", "policy": "idle", "tasks": "0;1"}, "bench_bad_field"),
    ({"suite": "reach2", "policy": "idle", "trials": 0}, "bench_bad_field"),
    ({"suite": "reach2", "policy": "idle", "trials": True}, "bench_bad_field"),
    ({"suite": "reach2", "policy": "idle", "options": {"a b": 1}}, "bench_bad_field"),
    ({"suite": "reach2", "policy": "idle", "options": {"a": [1]}}, "bench_bad_field"),
    ({"suite": "reach2", "policy": "idle", "policy_options": {"a": "x\ny"}}, "bench_bad_field"),
])
def test_bad_requests_are_refused(fake, req, code):
    with pytest.raises(benchrun.LaunchError) as e:
        _launcher(fake).start(req)
    assert e.value.code == code
    assert not (fake / "argv.json").exists()


def test_policy_file_must_exist_and_is_passed_as_one_argument(fake, tmp_path):
    p = tmp_path / "my policy.py"
    p.write_text("")
    assert benchrun.check_policy(f"{p}:MyPolicy") == f"{p}:MyPolicy"
    assert benchrun.check_policy("pkg.mod:Cls") == "pkg.mod:Cls"


def test_one_run_at_a_time_and_stop_sends_sigint(fake, monkeypatch):
    monkeypatch.setenv("FAKE_HIBENCH_STEP_S", "30")
    lc = _launcher(fake)
    lc.start({"suite": "reach2", "policy": "idle"})
    _wait(lc, "running")
    with pytest.raises(benchrun.LaunchError) as e:
        lc.start({"suite": "reach2", "policy": "idle"})
    assert e.value.code == "bench_busy"
    time.sleep(0.5)   # let it install its SIGINT handler
    assert lc.stop(wait_s=5)["run"]["state"] == "stopping"
    st = _wait(lc)
    assert st["run"]["returncode"] == 130 and "interrupted" in st["log"]
    assert st["run"]["stopped"]
    with pytest.raises(benchrun.LaunchError):
        lc.stop()


def test_stop_escalates_to_sigterm(fake, monkeypatch):
    monkeypatch.setenv("FAKE_HIBENCH_STEP_S", "30")
    monkeypatch.setenv("FAKE_HIBENCH_IGNORE_INT", "1")
    lc = _launcher(fake)
    lc.start({"suite": "reach2", "policy": "idle"})
    _wait(lc, "running")
    time.sleep(0.5)
    t0 = time.time()
    lc.stop(wait_s=0.5)
    st = _wait(lc)
    assert st["run"]["returncode"] == -15 and time.time() - t0 < 5


def test_stop_s_from_env(monkeypatch):
    monkeypatch.setenv("HIUI_BENCH_STOP_S", "2.5")
    assert benchrun.stop_seconds() == 2.5
    monkeypatch.setenv("HIUI_BENCH_STOP_S", "x")
    assert benchrun.stop_seconds() == benchrun.STOP_S


def test_api_local(fake):
    lc = _launcher(fake)
    c = TestClient(create_app(launcher=lc))
    r = c.get("/api/bench/launch").json()
    assert r["available"] and r["may_start"] and r["run"] is None
    r = c.post("/api/bench/launch", json={"suite": "nope", "policy": "idle"})
    assert r.status_code == 400 and r.json()["code"] == "bench_no_suite"
    # Another site's page cannot start code here.
    r = c.post("/api/bench/launch", json={"suite": "reach2", "policy": "idle"},
               headers={"origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "bench_not_allowed"
    r = c.post("/api/bench/launch", json={"suite": "reach2", "policy": "idle"})
    assert r.status_code == 200 and r.json()["run"]["suite"] == "reach2"
    _wait(lc)


def test_api_without_launcher():
    assert TestClient(create_app()).get("/api/bench/launch").status_code == 404


def _login(c, users, name, role=None, admin_code=None):
    if admin_code:
        users.register(name, "password1", admin_code)
    else:
        users.register(name, "password1")
        users.approve(name)
        if role:
            users.set_role(name, role, by="admin")
    r = c.post("/api/auth/login", json={"name": name, "password": "password1"})
    assert r.status_code == 200


def test_agent_account_cannot_start(fake, tmp_path):
    users = UserStore(tmp_path / "users.json")
    lc = _launcher(fake)
    app = create_app(users=users, launcher=lc)
    admin, robot = TestClient(app), TestClient(app)
    _login(admin, users, "admin", admin_code=users.setup_code)
    _login(robot, users, "bot", role="agent")
    assert robot.get("/api/bench/launch").json()["may_start"] is False
    r = robot.post("/api/bench/launch", json={"suite": "reach2", "policy": "idle"})
    assert r.status_code == 403
    assert not (fake / "argv.json").exists()
    assert TestClient(app).post("/api/bench/launch",
                                json={"suite": "reach2", "policy": "idle"}).status_code == 401
    r = admin.post("/api/bench/launch", json={"suite": "reach2", "policy": "idle"})
    assert r.status_code == 200 and r.json()["run"]["by"] == "admin"
    _wait(lc)


def test_agent_page_drives_a_run_started_here(fake, monkeypatch):
    """Bench page start -> the hiui_agent policy (fake MCP per episode) -> agent panel actions."""
    policy = Path(__file__).resolve().parents[1] / "examples" / "benchmark" / "hibench_policy.py"
    monkeypatch.setenv("FAKE_HIBENCH_WAIT_S", "20")
    lc = _launcher(fake)
    c = TestClient(create_app(launcher=lc))
    r = c.post("/api/bench/launch",
               json={"suite": "reach", "policy": f"{policy}:HiUiAgentPolicy"})
    assert r.status_code == 200

    def state(trial):
        end = time.time() + 10
        while time.time() < end:
            s = c.get("/api/agent/state")
            if s.status_code == 200 and s.json().get("source") == "bench":
                ep = s.json()["bench"]["episode"]
                if ep and ep["trial"] == trial and ep["state"] == "open":
                    return s.json()
            time.sleep(0.05)
        raise AssertionError(c.get("/api/agent/state").json())

    def act(kind, args):
        a = c.post("/api/agent/actions", json={"kind": kind, "args": args})
        assert a.status_code == 200, a.json()
        end = time.time() + 10
        while time.time() < end:
            got = c.get(f"/api/agent/actions/{a.json()['id']}").json()
            if got["status"] != "running":
                return got
            time.sleep(0.05)
        raise AssertionError(got)

    st = state(0)
    assert [g["id"] for g in st["groups"]] == ["arm:eef", "gripper:eef", "other", "episode"]
    moved = act("ee", {"ee": "eef", "d": [0.2, 0, 0]})
    assert moved["status"] == "done" and moved["clipped"]
    assert act("finish", {"success": False})["status"] == "done"
    state(1)
    assert c.post("/api/agent/episode/end").status_code == 200
    st = _wait(lc, timeout=20)
    assert st["run"]["returncode"] == 0
    token = json.loads((fake / "argv.json").read_text())["token"]
    assert token and len(token) >= 32
    log = next((fake / "results" / "ui").glob("*.episodes.jsonl")).read_text()
    recs = [json.loads(x) for x in log.splitlines()[1:]]
    assert [r["self_metrics"]["end"] for r in recs] == ["finish", "end"]
    assert recs[0]["self_success"] is False
    # The token reaches the policy only: not the result log, not the API.
    assert token not in log
    for path in ("/api/bench/launch", "/api/agent/state"):
        assert token not in c.get(path).text
