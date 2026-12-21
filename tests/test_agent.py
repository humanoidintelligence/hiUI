"""Agent mode (hiui.agent.actions): groups from capabilities, one bounded action at a time, the
agent's lease, a person taking over, and the agent account role.

Runs on hiRobot's toy body (no simulator); the walking tests need hiWBC's echo profile, the
arm test needs mink and the UR5e MuJoCo model (both skipped when missing).
"""

import json
import time

import pytest
from fastapi.testclient import TestClient

from hiui.agent import actions as agent_mod
from hiui.auth import UserStore
from hiui.server import agent_may, create_app


def _wait(pred, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


def _done(c, aid, timeout=8.0):
    out = {}

    def finished():
        out.update(c.get(f"/api/agent/actions/{aid}").json())
        return out.get("status") != "running"
    assert _wait(finished, timeout), out
    return out


@pytest.fixture
def g1(tmp_path):
    """The toy G1 (joint control) connected for agent mode."""
    with TestClient(create_app(agent_log_dir=tmp_path / "agent")) as c:
        r = c.post("/api/session", json={"config": "unitree_g1", "mode": "sim", "agent": True})
        assert r.status_code == 200, r.text
        yield c
        c.delete("/api/session")


def test_joint_robot_has_no_base_group(g1):
    st = g1.get("/api/agent/state").json()
    assert st["allowed"] and st["agent_control"] and st["holder"] == agent_mod.LEASE_NAME
    ids = [g["id"] for g in st["groups"]]
    assert "base" not in ids
    # The G1's hands get end effector buttons when mink is there (hiUI adds mink_ik in agent
    # mode, from the hands' frames); without it, they have none and the session says why.
    try:
        import mink  # noqa: F401
        assert any(i.startswith("arm:") for i in ids), g1.get("/api/session").json()["ik_note"]
    except ImportError:
        assert not any(i.startswith("arm:") for i in ids)
    assert ids[-1] == "other"
    # Buttons carry their label as an i18n key the page translates.
    assert all(b["label"]["key"].startswith("agent.btn.") for g in st["groups"]
               for b in g["buttons"])


def test_hold_runs_and_is_logged(g1, tmp_path):
    a = g1.post("/api/agent/actions", json={"kind": "hold"}).json()
    done = _done(g1, a["id"])
    assert done["status"] == "done" and done["result"]["key"] == "agent.res.held"
    assert g1.get("/api/agent/state").json()["last"]["id"] == a["id"]
    lines = [json.loads(x) for f in (tmp_path / "agent").glob("*.jsonl")
             for x in f.read_text().splitlines()]
    assert [x["id"] for x in lines] == [a["id"]] and lines[0]["config"] == "unitree_g1"


def test_unknown_or_foreign_actions_are_refused(g1):
    assert g1.post("/api/agent/actions", json={"kind": "fly"}).status_code == 403
    # The toy G1 does not walk: no base moves.
    assert g1.post("/api/agent/actions", json={"kind": "move", "args": {"dx": 0.2}}).status_code == 403
    r = g1.post("/api/agent/actions", json={"kind": "skill", "args": {"name": "nope"}})
    assert r.status_code == 403


def test_a_person_takes_over_and_the_agent_waits(g1):
    s = g1.app.state.sessions["session"]
    assert s.agent_control
    assert g1.post("/api/takeover").status_code == 200
    assert _wait(lambda: s.has_control and not s.agent_control)
    assert s.lease.name == "hiui"
    st = g1.get("/api/agent/state").json()
    assert not st["agent_control"] and st["holder"] == "hiui"
    # The agent does not take it back by itself; a person hands it over.
    assert g1.post("/api/agent/actions", json={"kind": "hold"}).status_code == 403
    assert g1.post("/api/agent/start").status_code == 200
    assert _wait(lambda: s.agent_control)


def test_estop_refuses_actions(g1):
    g1.post("/api/estop")
    r = g1.post("/api/agent/actions", json={"kind": "hold"})
    assert r.status_code == 403 and "e-stop" in r.json()["detail"]


def test_reset_after_an_estop_does_not_give_the_robot_back_to_the_agent(g1):
    """A person resets an e-stop: the robot is theirs then (lease hiui), and the agent waits
    for them to hand it back; hand back is refused while e-stopped."""
    s = g1.app.state.sessions["session"]
    assert s.agent_control
    g1.post("/api/estop")
    r = g1.post("/api/agent/start")
    assert r.status_code == 403 and "e-stop" in r.json()["detail"]
    assert g1.post("/api/reset").status_code == 200
    assert not s.estopped and s.has_control and not s.agent_control and s.lease.name == "hiui"
    assert g1.post("/api/agent/actions", json={"kind": "hold"}).status_code == 403
    assert g1.post("/api/agent/start").status_code == 200
    assert _wait(lambda: s.agent_control)


def test_a_failed_takeover_leaves_the_agent_running(g1, monkeypatch):
    s = g1.app.state.sessions["session"]
    hold = g1.post("/api/agent/actions", json={"kind": "hold"})   # makes the runner
    _done(g1, hold.json()["id"])
    r = g1.app.state.sessions["agent"]
    ended = []

    def refuse():
        raise PermissionError("read-only connection")
    monkeypatch.setattr(s, "take_over", refuse)
    monkeypatch.setattr(r, "interrupt", ended.append)
    assert g1.post("/api/takeover").status_code == 403
    assert s.agent_control and ended == []


def test_not_in_sim_is_refused():
    from hirobot import make_robot

    from hiui.robot.session import Session

    # A "view" session on the toy body (a real robot would be opened read-only).
    factory = lambda c, m, o, **kw: Session(c, m, o, robot_factory=lambda *a: make_robot(c), **kw)  # noqa: E731
    with TestClient(create_app(session_factory=factory)) as c:
        r = c.post("/api/session", json={"config": "unitree_g1", "mode": "view", "agent": True})
        assert r.status_code == 403
        c.post("/api/session", json={"config": "unitree_g1", "mode": "view"})
        assert c.post("/api/agent/actions", json={"kind": "hold"}).status_code == 403
        assert c.get("/api/agent/state").json()["allowed"] is False
        c.delete("/api/session")


# ------------------------------------------------------------------ walking (hiWBC echo)


@pytest.fixture
def walker(tmp_path):
    pytest.importorskip("hiwbc")
    from test_walking import _wbc_config

    with TestClient(create_app()) as c:
        r = c.post("/api/session", json={"config": _wbc_config(tmp_path), "mode": "sim",
                                         "agent": True})
        assert r.status_code == 200, r.text
        yield c, c.app.state.sessions["session"]
        c.delete("/api/session")


def _record_velocity(s):
    sent = []
    inner = s.set_velocity

    def rec(v):
        sent.append((time.monotonic(), list(v)))
        return inner(v)
    s.set_velocity = rec
    return sent


def test_walk_forward_repeats_the_command_and_stands(walker):
    c, s = walker
    ids = [g["id"] for g in c.get("/api/agent/state").json()["groups"]]
    assert "base" in ids
    sent = _record_velocity(s)
    a = c.post("/api/agent/actions", json={"kind": "move", "args": {"dx": 0.25}}).json()
    done = _done(c, a["id"])
    assert done["status"] == "done", done
    moving = [v for _, v in sent if v[0] > 0]
    assert len(moving) >= 3 and all(v[1] == 0 and v[2] == 0 for v in moving)
    # Repeated inside the walk timeout, so the robot never stops halfway.
    gaps = [b[0] - a[0] for a, b in zip(sent, sent[1:])]
    assert max(gaps) < 0.3
    assert sent[-1][1] == [0.0, 0.0, 0.0]
    # The toy body reports no base position: walked by time, and it says so.
    if s.snapshot().get("base_position") is None:
        assert done["result"]["key"] == "agent.res.moved_open"


def test_one_action_at_a_time_and_stop(walker):
    c, s = walker
    a = c.post("/api/agent/actions", json={"kind": "move", "args": {"dx": 0.5}}).json()
    r = c.post("/api/agent/actions", json={"kind": "turn", "args": {"deg": 15}})
    assert r.status_code == 409
    assert c.post("/api/agent/stop").json()["stopped"] == a["id"]
    done = _done(c, a["id"])
    assert done["status"] == "stopped" and done["result"]["key"] == "agent.res.stopped"


def test_estop_ends_the_running_action(walker):
    c, s = walker
    a = c.post("/api/agent/actions", json={"kind": "move", "args": {"dx": 0.5}}).json()
    time.sleep(0.2)
    c.post("/api/estop")
    assert _done(c, a["id"])["status"] == "estopped"


def test_takeover_ends_the_running_action(walker):
    c, s = walker
    a = c.post("/api/agent/actions", json={"kind": "turn", "args": {"deg": 45}}).json()
    time.sleep(0.2)
    c.post("/api/takeover")
    assert _done(c, a["id"])["status"] == "taken_over"
    assert not s.agent_control


def test_arguments_above_the_limit_are_clipped(walker):
    c, s = walker
    a = c.post("/api/agent/actions", json={"kind": "move", "args": {"dx": 3.0}}).json()
    assert a["clipped"] and a["args"]["dx"] == pytest.approx(agent_mod.LIMITS["move_m"])
    c.post("/api/agent/stop")
    a = c.post("/api/agent/actions", json={"kind": "turn", "args": {"deg": -170}}).json()
    assert a["clipped"] and a["args"]["deg"] == -agent_mod.LIMITS["turn_deg"]
    c.post("/api/agent/stop")


# ------------------------------------------------------------------ arm (mink_ik, MuJoCo)


def test_arm_gets_ik_and_moves_its_end_effector():
    pytest.importorskip("mink")
    pytest.importorskip("mujoco")
    from hiui.server import missing_model

    if missing_model("ur_ur5e_mujoco"):
        pytest.skip("UR5e MuJoCo model not installed")
    with TestClient(create_app()) as c:
        r = c.post("/api/session", json={"config": "ur_ur5e_mujoco", "mode": "sim", "agent": True})
        assert r.status_code == 200, r.text
        assert "cartesian" in [m.lower() for m in r.json()["action_modes"]], r.json()["ik_note"]
        st = c.get("/api/agent/state").json()
        arm = [g for g in st["groups"] if g["id"].startswith("arm:")]
        assert arm, st
        ee = arm[0]["id"].split(":", 1)[1]
        z0 = st["ee"][ee][2]
        a = c.post("/api/agent/actions", json={"kind": "ee", "args": {"ee": ee, "d": [0, 0, 0.02]}})
        done = _done(c, a.json()["id"], timeout=15)
        assert done["status"] == "done", done
        z1 = c.get("/api/agent/state").json()["ee"][ee][2]
        assert z1 - z0 == pytest.approx(0.02, abs=0.006)
        # The result says how far it went and how far off it stopped, both in mm.
        res = done["result"]
        assert res["key"] == "agent.res.ee_done" and set(res["args"]) == {"moved_mm",
                                                                          "residual_mm"}
        assert res["args"]["moved_mm"] == pytest.approx(20, abs=6)
        assert res["args"]["residual_mm"] <= 20
        c.delete("/api/session")


# ------------------------------------------------------------------ agent accounts


def test_agent_may_paths():
    assert agent_may("POST", "/api/agent/actions") and agent_may("POST", "/api/estop")
    assert agent_may("GET", "/api/session") and agent_may("GET", "/api/cameras/head.mjpg")
    for path in ("/api/reset", "/api/targets", "/api/session", "/api/claim", "/api/takeover",
                 "/api/motion", "/api/velocity", "/api/skills/x/run", "/api/agent/start",
                 "/api/gripper"):
        assert not agent_may("POST", path), path
    assert not agent_may("DELETE", "/api/session")
    assert not agent_may("GET", "/api/auth/users")


def _login(c, name, pw):
    r = c.post("/api/auth/login", json={"name": name, "password": pw})
    assert r.status_code == 200, r.text


def test_agent_account_is_limited(tmp_path):
    store = UserStore(tmp_path / "users.json")
    store.register("admin", "secret123", store.setup_code)
    store.register("bot", "secret123")
    store.approve("bot")
    assert store.set_role("bot", "agent", by="admin")["role"] == "agent"
    with pytest.raises(Exception):
        store.set_role("admin", "agent", by="bot")   # an admin can't be an agent
    with TestClient(create_app(users=store)) as c:
        _login(c, "admin", "secret123")
        assert c.post("/api/session", json={"config": "unitree_g1", "mode": "sim",
                                            "agent": True}).status_code == 200
        _login(c, "bot", "secret123")
        assert c.get("/api/auth/me").json()["user"]["role"] == "agent"
        for path in ("/api/reset", "/api/targets", "/api/takeover", "/api/agent/start"):
            r = c.post(path, json={"targets": {}})
            assert r.status_code == 403 and r.json()["code"] == "agent_only", path
        assert c.delete("/api/session").status_code == 403
        assert c.get("/api/agent/state").status_code == 200
        assert c.post("/api/agent/actions", json={"kind": "hold"}).status_code == 200
        _login(c, "admin", "secret123")
        c.delete("/api/session")


def test_old_accounts_read_as_user(tmp_path):
    path = tmp_path / "users.json"
    store = UserStore(path)
    store.register("admin", "secret123", store.setup_code)
    data = json.loads(path.read_text())
    for u in data["users"].values():
        u.pop("role", None)
    path.write_text(json.dumps(data))
    assert UserStore(path).users()[0]["role"] == "user"


def test_role_api(tmp_path):
    store = UserStore(tmp_path / "users.json")
    store.register("admin", "secret123", store.setup_code)
    store.register("bot", "secret123")
    with TestClient(create_app(users=store)) as c:
        _login(c, "admin", "secret123")
        r = c.post("/api/auth/users/bot/role", json={"role": "agent"})
        assert r.status_code == 200 and r.json()["role"] == "agent"
        assert c.post("/api/auth/users/bot/role", json={"role": "god"}).status_code == 400
        assert c.post("/api/auth/users/admin/role", json={"role": "agent"}).status_code == 400


def test_a_persons_command_takes_over_from_the_agent(g1):
    """While the agent holds the robot, a person's slider (POST /api/targets) takes it over
    first: the command goes in under the person's lease (hiui), never the agent's."""
    s = g1.app.state.sessions["session"]
    assert s.agent_control and g1.get("/api/session").status_code == 200
    assert s.snapshot()["agent_control"] is True and s.snapshot()["control"] is True
    name = s.joint_names[0]
    assert g1.post("/api/targets", json={"targets": {name: 0.0}}).status_code == 200
    assert s.has_control and not s.agent_control and s.lease.name == "hiui"
    assert s.snapshot()["agent_control"] is False
    assert g1.post("/api/agent/actions", json={"kind": "hold"}).status_code == 403


def test_the_lease_button_does_not_release_the_agents_lease(g1):
    s = g1.app.state.sessions["session"]
    r = g1.post("/api/release")
    assert r.status_code == 409 and "take over" in r.json()["detail"]
    assert s.agent_control
