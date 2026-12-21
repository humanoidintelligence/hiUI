"""Agent mode on a hiBench episode (hiui.agent.bench), against a fake MCP server and link files."""

import base64
import json
import math
import os
import stat
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fake_mcp import FakeMcp
from fake_monitor import TINY_JPEG
from hiui.agent import actions as agent_mod
from hiui.agent import bench as ba
from hiui.auth import UserStore
from hiui.server import create_app

TOKEN = "tok-" + "x" * 40


def _wait(pred, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


def _episode(link, url, eid="ab01", state="open", simulated=True, **kw):
    data = {"v": 1, "id": eid, "url": url if state == "open" else None, "state": state,
            "benchmark": "libero_spatial", "task_id": 3, "trial": 1, "seed": 1,
            "instruction": "pick up the bowl", "max_steps": 220, "max_wall_s": None,
            "wait_s": 300.0, "simulated": simulated, **kw}
    (link / "episode.json").write_text(json.dumps(data))


@pytest.fixture
def mcp():
    m = FakeMcp(TOKEN)
    yield m
    m.close()


@pytest.fixture
def runner(tmp_path, mcp):
    link = tmp_path / "link"
    link.mkdir(mode=0o700)
    going = {"v": True}
    r = ba.BenchAgentRunner("ui/run1", link, TOKEN, lambda: going["v"], log_dir=tmp_path / "log")
    r.going_flag = going
    yield r
    r.close()


def _open(runner, mcp, **kw):
    _episode(runner.link, mcp.url, **kw)
    assert _wait(lambda: runner.episode is not None and runner.episode.id == kw.get("eid", "ab01"))


def _finish(runner, a, timeout=5.0):
    assert _wait(lambda: a.status != "running", timeout), a.as_dict()
    return a


def test_check_url():
    assert ba.check_url("http://127.0.0.1:4567/mcp") == "http://127.0.0.1:4567/mcp"
    for bad in ("https://127.0.0.1:1/mcp", "http://localhost:1/mcp", "http://10.0.0.1:1/mcp",
                "http://127.0.0.1/mcp", "http://u:p@127.0.0.1:1/mcp", "http://127.0.0.1:1/m?x=1",
                None, 5):
        with pytest.raises(ValueError):
            ba.check_url(bad)


def test_client_needs_the_token(mcp):
    with pytest.raises(ba.McpError, match="401"):
        ba.McpClient(mcp.url, "wrong").connect()
    c = ba.McpClient(mcp.url, TOKEN)
    c.connect()
    assert c.call("describe_robot")["data"]["name"] == "fake-arm"
    assert TOKEN not in repr(c)


def test_read_episode_checks_its_fields(tmp_path):
    _episode(tmp_path, "http://127.0.0.1:9/mcp")
    assert ba.read_episode(tmp_path)["instruction"] == "pick up the bowl"
    _episode(tmp_path, "http://evil.example:9/mcp")
    assert ba.read_episode(tmp_path) is None
    _episode(tmp_path, "http://127.0.0.1:9/mcp", eid="../x")
    assert ba.read_episode(tmp_path) is None
    (tmp_path / "episode.json").write_text("{" * 10)
    assert ba.read_episode(tmp_path) is None


def test_groups_and_page_state(runner, mcp):
    assert not runner.seen and runner.why_not().startswith("waiting")
    _open(runner, mcp)
    st = runner.page_state()
    assert st["source"] == "bench" and st["blocked"] == ""
    assert st["bench"]["episode"]["task_id"] == 3 and st["bench"]["episode"]["state"] == "open"
    assert st["bench"]["track"] == "standard"   # a run started without --track
    ids = [g["id"] for g in st["groups"]]
    assert ids == ["arm:eef", "gripper:eef", "other", "episode"]
    assert st["ee"] == {"eef": [0.4, 0.0, 0.3]} and st["gripper"] == {"eef": 1.0}
    text = json.dumps(st)
    assert TOKEN not in text and mcp.url not in text
    # The page reads the observation once when the episode opens (the monitor shows it).
    assert [n for n, _ in mcp.calls][:2] == ["describe_robot", "get_observation"]


def test_ee_move_is_one_bounded_move_to_pose(runner, mcp):
    _open(runner, mcp)
    a = _finish(runner, runner.submit("ee", {"ee": "eef", "d": [0.0, 0.0, 0.5]}))
    assert a.status == "done" and a.clipped and a.args["d"] == [0.0, 0.0, 0.05]
    assert a.result == {"key": "agent.res.ee_done", "args": {"moved_mm": 50.0, "residual_mm": 1.0}}
    name, args = mcp.calls[-1]
    assert name == "move_to_pose" and args["timeout"] == agent_mod.LIMITS["seconds"]
    assert args["targets"]["eef"][2] == pytest.approx(0.35) and args["gripper"] == {"eef": 1.0}
    assert args["max_linear_speed"] == ba.EE_SPEED and args["images"] is False
    assert runner.page_state()["ee"]["eef"][2] == 0.35


def test_gripper_sends_half_a_second_in_chunks(runner, mcp):
    _open(runner, mcp)
    a = _finish(runner, runner.submit("gripper", {"ee": "eef", "open": False}))
    assert a.status == "done" and a.result["args"] == {"want": 0.0, "got": 0.0}
    sends = [args for n, args in mcp.calls if n == "send_actions"]
    assert [len(s["actions"]) for s in sends] == [5]   # 10 Hz for 0.5 s, max_steps 5
    assert sends[0]["actions"][0]["mode"] == "cartesian"


def test_one_at_a_time_and_stop(runner, mcp):
    mcp.move_s = 3.0
    _open(runner, mcp)
    a = runner.submit("ee", {"ee": "eef", "d": [0.02, 0, 0]})
    with pytest.raises(agent_mod.Busy):
        runner.submit("hold")
    assert runner.stop() is a
    _finish(runner, a)
    assert a.status == "stopped" and mcp.stops == 1


def test_episode_over_ends_the_action_and_blocks(runner, mcp):
    mcp.budget = 3
    _open(runner, mcp)
    a = _finish(runner, runner.submit("gripper", {"ee": "eef", "open": False}))
    assert a.status == ba.EPISODE_OVER and a.result["key"] == "agent.res.episode_over"
    assert "ended" in runner.why_not()
    with pytest.raises(agent_mod.Refused):
        runner.submit("hold")
    # The next episode opens a new session and the page acts again.
    mcp.budget, mcp.steps = 40, 0
    _open(runner, mcp, eid="ab02")
    assert runner.why_not() == "" and runner.episodes == 2 and len(mcp.sessions) == 2


def test_policy_closing_the_episode_ends_a_running_action(runner, mcp):
    mcp.move_s = 3.0
    _open(runner, mcp)
    a = runner.submit("ee", {"ee": "eef", "d": [0.02, 0, 0]})
    time.sleep(0.2)
    _episode(runner.link, mcp.url, state="closed", reason="idle")
    _finish(runner, a)
    assert a.status == ba.EPISODE_OVER and runner.episode.reason == "idle"


def test_an_action_after_success_says_the_episode_ended_in_success(runner, mcp):
    _open(runner, mcp)
    _episode(runner.link, mcp.url, state="closed", reason="success")
    assert _wait(lambda: runner.episode.closed)
    with pytest.raises(ba.Refused, match=r"ended \(success\)"):
        runner.submit("gripper", {"ee": "eef", "open": True})


def test_finish_writes_the_reply(runner, mcp):
    _open(runner, mcp)
    a = _finish(runner, runner.submit("finish", {"success": True}))
    assert a.status == "done" and a.result == {"key": "agent.res.reported_success", "args": {}}
    reply = json.loads((runner.link / "reply.json").read_text())
    assert reply["episode"] == "ab01" and reply["kind"] == "finish" and reply["success"] is True
    assert stat.S_IMODE(os.stat(runner.link / "reply.json").st_mode) == 0o600
    assert "reported" in runner.why_not()


def test_estop_and_takeover(runner, mcp):
    _open(runner, mcp)
    runner.interrupt(agent_mod.TAKEN_OVER)
    assert "took over" in runner.why_not() and mcp.calls[-1][0] == "hold"
    runner.hand_back()
    assert runner.why_not() == ""
    runner.interrupt(agent_mod.ESTOPPED)
    assert runner.why_not().startswith("e-stopped")
    runner.hand_back()
    assert runner.why_not().startswith("e-stopped")   # locked until the run ends


def test_a_takeover_ends_with_its_episode(runner, mcp):
    """Taken over in one episode, the next one starts with the agent (its clock would run
    while nobody acts otherwise); the page reason is in its language."""
    _open(runner, mcp)
    runner.interrupt(agent_mod.TAKEN_OVER)
    st = runner.page_state()
    assert not st["agent_control"]
    assert st["blocked_text"] == {"key": "agent.bench_why.taken_over", "args": {}}
    _open(runner, mcp, eid="ab02")
    assert runner.agent_control and runner.why_not() == ""
    assert runner.page_state()["blocked_text"] is None


def test_a_takeover_between_check_and_start_refuses_the_action(runner, mcp, monkeypatch):
    """submit checks again under the lock: a takeover landing after the first check (outside
    the lock) refuses the action instead of letting it run."""
    _open(runner, mcp)
    real = runner.why_not
    calls = {"n": 0}

    def racing():
        calls["n"] += 1
        if calls["n"] == 1:
            out = real()
            runner.agent_control = False     # a person takes over right after the check
            return out
        return real()
    monkeypatch.setattr(runner, "why_not", racing)
    with pytest.raises(agent_mod.Refused, match="took over"):
        runner.submit("hold")
    assert runner._current is None


def test_real_robots_are_refused(runner, mcp):
    _open(runner, mcp, simulated=False)
    assert "not simulated" in runner.why_not() and runner.episode.client is None
    assert not mcp.calls


def test_log_has_no_token(runner, mcp, tmp_path):
    _open(runner, mcp)
    _finish(runner, runner.submit("hold"))
    text = "".join(p.read_text() for p in (tmp_path / "log").glob("*.jsonl"))
    line = json.loads(text.splitlines()[-1])
    assert line["source"] == "bench" and line["episode"]["task_id"] == 3
    assert TOKEN not in text and mcp.url not in text


class FakeLauncher:
    """What hiui.server needs of a Launcher for agent mode: agent_link() and status()."""

    def __init__(self, link, token):
        self.ln = {"run": "ui/run1", "link": str(link), "token": token, "pid": 1, "going": True}
        self.on_start = None

    def agent_link(self):
        return dict(self.ln)

    def status(self):
        return {"run": None, "output": []}

    def info(self):
        return {"available": False}


@pytest.fixture
def app(tmp_path, mcp):
    link = tmp_path / "link"
    link.mkdir(mode=0o700)
    lc = FakeLauncher(link, TOKEN)
    with TestClient(create_app(agent_log_dir=tmp_path / "agent", launcher=lc)) as c:
        c.launcher, c.link = lc, link
        yield c


def _bench_state(c, pred, timeout=5.0):
    out = {}

    def ok():
        out.update(c.get("/api/agent/state").json())
        return pred(out)
    assert _wait(ok, timeout), out
    return out


def test_routes_drive_the_episode(app, mcp):
    # Before the run opens an episode the page still drives the (absent) local robot.
    assert app.get("/api/agent/state").status_code == 409
    _episode(app.link, mcp.url)
    st = _bench_state(app, lambda s: s.get("source") == "bench" and s["groups"])
    assert TOKEN not in json.dumps(st) and mcp.url not in json.dumps(st)
    assert st["bench"]["track"] == "standard"
    a = app.post("/api/agent/actions", json={"kind": "ee", "args": {"ee": "eef",
                                                                     "d": [0.02, 0, 0]}}).json()
    _wait(lambda: app.get(f"/api/agent/actions/{a['id']}").json()["status"] != "running")
    assert app.get(f"/api/agent/actions/{a['id']}").json()["status"] == "done"
    # Walking and skills are not offered on an episode.
    r = app.post("/api/agent/actions", json={"kind": "move", "args": {"dx": 0.25}})
    assert r.status_code == 403
    # A person takes over, then hands it back; ending the episode writes the reply.
    assert app.post("/api/takeover").json() == {"control": True}
    assert not app.get("/api/agent/state").json()["agent_control"]
    assert app.post("/api/agent/start").json()["agent_control"]
    st = app.post("/api/agent/episode/end").json()
    assert st["bench"]["episode"]["state"] == "finished"
    assert json.loads((app.link / "reply.json").read_text())["kind"] == "end"
    # E-stop locks the runner for the rest of the run.
    assert app.post("/api/estop").json() == {"estopped": True}
    assert app.post("/api/agent/start").status_code == 403
    # The run ends: the page shows that, then follows the robot once one connects.
    app.launcher.ln["going"] = False
    st = app.get("/api/agent/state").json()
    assert st["source"] == "bench" and st["blocked"] == "the evaluation has ended"


class FakeLive:
    """The run's live view (hiui.bench.live.Watcher): one camera with one JPEG."""

    def snapshot(self):
        return {"status": "live", "cameras": [{"name": "agentview", "n": 1}]}

    def frame(self, camera):
        return TINY_JPEG if camera == "agentview" else None


def test_mcp_observe_on_an_episode_has_the_monitor_frame(app, mcp):
    from test_mcp import Mcp

    _episode(app.link, mcp.url)
    _bench_state(app, lambda s: s.get("source") == "bench" and s["groups"])
    m = Mcp(app)
    m.connect()
    # No monitor frame yet: text only.
    app.app.state.bench_live = None
    assert [b["type"] for b in m.call("agent_observe")["content"]] == ["text"]
    # The monitor's first camera, as the agent panel shows it.
    app.app.state.bench_live = FakeLive()
    obs = m.call("agent_observe")
    assert [b["type"] for b in obs["content"]] == ["text", "text", "image"]
    assert obs["content"][1]["text"] == "camera agentview:"
    assert base64.b64decode(obs["content"][2]["data"]) == TINY_JPEG


def test_agent_accounts_cannot_end_an_episode_or_hand_back(tmp_path, mcp):
    link = tmp_path / "link"
    link.mkdir(mode=0o700)
    store = UserStore(tmp_path / "users.json")
    store.register("admin", "secret123", store.setup_code)
    store.register("bot", "secret123")
    store.approve("bot")
    store.set_role("bot", "agent", by="admin")
    lc = FakeLauncher(link, TOKEN)
    with TestClient(create_app(users=store, agent_log_dir=tmp_path / "agent",
                               launcher=lc)) as c:
        r = c.post("/api/auth/login", json={"name": "bot", "password": "secret123"})
        assert r.status_code == 200, r.text
        _episode(link, mcp.url)
        _bench_state(c, lambda s: s.get("source") == "bench" and s["groups"])
        assert c.post("/api/agent/episode/end").status_code == 403
        assert c.post("/api/takeover").status_code == 403   # agent_may: not an agent route
        assert c.post("/api/agent/start").status_code == 403   # only a person hands back
        a = c.post("/api/agent/actions", json={"kind": "finish", "args": {"success": False}})
        assert a.status_code == 200, a.text


@pytest.fixture
def joints_mcp():
    m = FakeMcp(TOKEN, robot="joints")
    yield m
    m.close()


def test_position_suite_gets_joint_buttons(runner, joints_mcp):
    _open(runner, joints_mcp)
    st = runner.page_state()
    ids = [g["id"] for g in st["groups"]]
    assert ids == ["joints", "other", "episode"] and st["bench_note"] == ""
    g = st["groups"][0]
    assert g["fold"] and g["title"] == {"key": "agent.group.joints", "args": {"n": 2}}
    labels = [b["label"]["key"] for b in g["buttons"]]
    # j1 turns (5 degrees), the finger slides (its limits span 4 cm: 2 cm steps).
    assert labels == ["agent.btn.joint_plus", "agent.btn.joint_minus",
                      "agent.btn.joint_plus_m", "agent.btn.joint_minus_m"]
    assert g["buttons"][0]["args"] == {"joint": "j1", "d": agent_mod.JOINT_STEP_RAD}
    assert st["joints"] == {"j1": 0.0, "finger": 1.0}


def test_joint_step_is_closed_loop_position_actions(runner, joints_mcp):
    _open(runner, joints_mcp)
    a = _finish(runner, runner.submit("joint", {"joint": "j1", "d": 1.0}))
    # Clipped to 10 degrees; the fake moves 0.02 rad a step, so it takes about 9 steps.
    assert a.clipped and a.args["d"] == agent_mod.LIMITS["joint_rad"]
    assert a.status == "done" and a.result["key"] == "agent.res.joint", a.as_dict()
    assert a.result["args"]["goal"] == pytest.approx(10.0, abs=0.1)
    sends = [args for n, args in joints_mcp.calls if n == "send_actions"]
    act = sends[0]["actions"][0]
    # Every joint is in the target, the others where they were.
    assert act == {"mode": "position", "joint_target": {"j1": pytest.approx(0.1745, abs=1e-3),
                                                        "finger": 0.01}}
    assert all(len(s["actions"]) <= 5 for s in sends)
    assert joints_mcp.q["j1"] == pytest.approx(0.1745, abs=agent_mod.JOINT_TOL_RAD)


def test_joint_step_stays_inside_the_limits(runner, joints_mcp):
    joints_mcp.q["finger"] = 0.035
    _open(runner, joints_mcp)
    a = _finish(runner, runner.submit("joint", {"joint": "finger", "d": 0.02}))
    assert a.clipped and a.result["args"]["limit"] is True
    assert a.result["key"] == "agent.res.joint_m" and a.result["args"]["goal"] == 4.0


def test_joint_refusals(runner, joints_mcp):
    _open(runner, joints_mcp)
    for args in ({"joint": "nope", "d": 0.1}, {"joint": "j1", "d": 0}, {"joint": "j1"}):
        with pytest.raises(agent_mod.Refused):
            runner.submit("joint", args)
    with pytest.raises(agent_mod.Refused, match="base velocity"):
        runner.submit("move", {"dx": 0.25, "dy": 0})


def test_joint_step_that_cannot_get_there_stalls(runner, joints_mcp):
    joints_mcp.MAX_DQ = 0.0   # the joint does not move
    _open(runner, joints_mcp)
    a = _finish(runner, runner.submit("joint", {"joint": "j1", "d": 0.05}))
    assert a.result["key"] == "agent.res.joint_stalled"
    sent = sum(len(s["actions"]) for n, s in joints_mcp.calls if n == "send_actions")
    assert sent <= 12   # about JOINT_STALL_S at 10 Hz, not the whole LIMITS["seconds"]


@pytest.fixture
def base_mcp():
    m = FakeMcp(TOKEN, robot="base", budget=100)
    yield m
    m.close()


def test_base_velocity_suite_gets_move_and_turn(runner, base_mcp):
    _open(runner, base_mcp)
    st = runner.page_state()
    assert [g["id"] for g in st["groups"]] == ["base", "other", "episode"]
    kinds = [(b["kind"], b["label"]["key"]) for b in st["groups"][0]["buttons"]]
    # A point agent (no joints): forward and turns only.
    assert kinds == ([("move", "agent.btn.forward")] * 2 + [("turn", "agent.btn.turn_left")] * 2
                     + [("turn", "agent.btn.turn_right")] * 2)
    with pytest.raises(agent_mod.Refused, match="sideways"):
        runner.submit("move", {"dx": 0, "dy": 0.25})
    with pytest.raises(agent_mod.Refused, match="backwards"):
        runner.submit("move", {"dx": -0.25, "dy": 0})


def test_base_move_is_whole_steps_at_the_suite_rate(runner, base_mcp):
    _open(runner, base_mcp)
    a = _finish(runner, runner.submit("move", {"dx": 0.5, "dy": 0}))
    assert a.status == "done" and a.result["key"] == "agent.res.moved"
    assert a.result["args"]["m"] == pytest.approx(0.5)
    acts = [x for n, s in base_mcp.calls if n == "send_actions" for x in s["actions"]]
    # VLN-CE takes exactly [0.25, 0, 0] a step at 1 Hz: two steps.
    assert acts == [{"mode": "base_velocity", "base_velocity": [0.25, 0.0, 0.0]}] * 2
    a = _finish(runner, runner.submit("turn", {"deg": -15}))
    assert a.result["key"] == "agent.res.turned" and a.result["args"]["deg"] == 15.0
    last = [x for n, s in base_mcp.calls if n == "send_actions" for x in s["actions"]][-1]
    assert last["base_velocity"][2] == pytest.approx(-math.radians(15))
    # Clipped to LIMITS["turn_deg"]: three 15-degree steps.
    a = _finish(runner, runner.submit("turn", {"deg": 90}))
    assert a.clipped and a.args["deg"] == agent_mod.LIMITS["turn_deg"]
    assert a.result["args"]["deg"] == 45.0


def test_motion_latent_suite_has_no_buttons_and_says_why(runner):
    m = FakeMcp(TOKEN, robot="latent")
    try:
        _open(runner, m)
        st = runner.page_state()
        assert [g["id"] for g in st["groups"]] == ["other", "episode"]
        assert st["bench_note"] == "agent.bench_note.latent"
    finally:
        m.close()


def test_arm_suite_has_no_note(runner, mcp):
    _open(runner, mcp)
    assert runner.page_state()["bench_note"] == ""


def test_an_ee_move_of_exactly_the_limit_is_not_clipped(runner, mcp):
    from hiui.agent.actions import LIMITS

    _open(runner, mcp)
    a = _finish(runner, runner.submit("ee", {"ee": "eef", "d": [LIMITS["ee_m"], 0, 0]}))
    assert a.clipped is False
    a = _finish(runner, runner.submit("ee", {"ee": "eef", "d": [LIMITS["ee_m"] * 1.01, 0, 0]}))
    assert a.clipped is True


def test_a_move_after_closing_on_something_wide_keeps_the_gripper_closed(runner, mcp):
    """LIBERO takes the gripper as an absolute command: a move must send the last command
    (0, closed), not the reading (0.8 with a can in the hand), or the can drops."""
    _open(runner, mcp)
    mcp.grip_stop = 0.8
    a = _finish(runner, runner.submit("gripper", {"ee": "eef", "open": False}))
    assert a.result["args"]["got"] == 0.8
    _finish(runner, runner.submit("ee", {"ee": "eef", "d": [0, 0, 0.05]}))
    moves = [args for n, args in mcp.calls if n == "move_to_pose"]
    assert moves[-1]["gripper"] == {"eef": 0.0}
    _finish(runner, runner.submit("gripper", {"ee": "eef", "open": True}))
    _finish(runner, runner.submit("ee", {"ee": "eef", "d": [0, 0, -0.05]}))
    moves = [args for n, args in mcp.calls if n == "move_to_pose"]
    assert moves[-1]["gripper"] == {"eef": 1.0}


def test_the_panel_says_the_step_budget_is_the_agent_tracks(tmp_path, mcp):
    """A run the launcher started with --track agent: bench_state says so, and the panel
    labels the budget with it (agent.bench_steps_agent, in every language)."""
    link = tmp_path / "link"
    link.mkdir(mode=0o700)
    lc = FakeLauncher(link, TOKEN)
    lc.ln["track"] = "agent"
    with TestClient(create_app(agent_log_dir=tmp_path / "agent", launcher=lc)) as c:
        _episode(link, mcp.url, max_steps=660)
        st = _bench_state(c, lambda s: s.get("source") == "bench" and s["groups"])
        assert st["bench"]["track"] == "agent" and st["bench"]["episode"]["max_steps"] == 660
    web = Path(ba.__file__).resolve().parents[1] / "web"
    js = (web / "app.js").read_text()
    assert 'bench.track === "agent" ? "agent.bench_steps_agent"' in js
    i18n = (web / "i18n.js").read_text()
    assert i18n.count('"agent.bench_steps_agent"') == i18n.count('"agent.bench_steps_val"') == 2
    assert i18n.count('"agent.bench_steps_standard"') == 2



def test_actions_file_counts_actions_by_source(runner, mcp):
    # Every started action but finish counts, by where it came from; refused ones do not.
    _open(runner, mcp)
    _finish(runner, runner.submit("gripper", {"ee": "eef", "open": False}))
    _finish(runner, runner.submit("hold", {}, via="mcp"))
    with pytest.raises(agent_mod.Refused):
        runner.submit("ee", {"ee": "eef", "d": [0, 0, 0]})
    data = json.loads((runner.link / "actions.json").read_text())
    assert data == {"episode": "ab01", "agent_actions": 2,
                    "agent_actions_by_via": {"page": 1, "mcp": 1}}
    assert stat.S_IMODE(os.stat(runner.link / "actions.json").st_mode) == 0o600
    _finish(runner, runner.submit("finish", {"success": True}))
    assert json.loads((runner.link / "actions.json").read_text())["agent_actions"] == 2


# A tiny world: a free box on a table, as a scene event's MJCF.
SCENE_XML = """<mujoco><worldbody>
  <body name="table" pos="0 0 0.4"><geom type="box" size="0.5 0.5 0.02"/></body>
  <body name="cube"><freejoint/><geom type="box" size="0.02 0.02 0.02" rgba="1 0 0 1"/></body>
</worldbody></mujoco>"""


class SceneLive(FakeLive):
    """The run's live view with the episode's world (the monitor's scene and scene_state)."""

    def __init__(self, qpos=None, n=1, xml=SCENE_XML):
        self.qpos, self.n, self.xml = qpos, n, xml

    def snapshot(self):
        return {**super().snapshot(), "scene": {"n": self.n, "nq": 7}}

    def scene(self):
        if self.xml is None:
            return None
        return {"n": self.n, "xml": self.xml, "nq": 7, "task_id": 3, "trial": 1}

    def scene_qpos(self):
        return self.qpos


def test_episode_scene_is_the_3d_model(app, mcp):
    # No robot, no episode: no model.
    assert app.get("/api/model").status_code == 409
    _episode(app.link, mcp.url)
    _bench_state(app, lambda s: s.get("source") == "bench" and s["groups"])
    # The episode has sent no scene: the view says so.
    app.app.state.bench_live = SceneLive(xml=None)
    info = app.get("/api/model").json()
    assert info["available"] is False and info["reason"] == "no_scene"
    assert app.get("/api/model/pose").status_code == 404
    live = app.app.state.bench_live = SceneLive()
    info = app.get("/api/model").json()
    assert info["available"] and info["scene"] is True
    assert info["bodies"] == ["table", "cube"]
    # Before any scene_state the world keeps its compiled pose; then it follows qpos.
    p0 = app.get("/api/model/pose").json()
    assert p0["key"] == info["key"] and p0["pose"][1][:3] == [0, 0, 0]
    live.qpos = [0.1, -0.2, 0.43, 1, 0, 0, 0]
    p1 = app.get("/api/model/pose").json()
    assert p1["pose"][1][:3] == [0.1, -0.2, 0.43]
    assert app.get("/api/model/mesh/0", params={"k": info["key"]}).status_code == 404  # no mesh
    # A new scene (the next task): compiled again. A body moved only: the same drawing (the
    # key hashes geoms in body frames), the pose differs; another geom: another key.
    app.app.state.bench_live = SceneLive(n=2, xml=SCENE_XML.replace('pos="0 0 0.4"', 'pos="0 0 0.5"'))
    assert app.get("/api/model").json()["key"] == info["key"]
    assert app.get("/api/model/pose").json()["pose"][0][2] == 0.5
    app.app.state.bench_live = SceneLive(n=3, xml=SCENE_XML.replace("0.5 0.5 0.02", "0.6 0.6 0.02"))
    assert app.get("/api/model").json()["key"] != info["key"]


def test_episode_scene_is_for_people_only(tmp_path, mcp):
    link = tmp_path / "link"
    link.mkdir(mode=0o700)
    store = UserStore(tmp_path / "users.json")
    store.register("admin", "secret123", store.setup_code)
    store.register("bot", "secret123")
    store.approve("bot")
    store.set_role("bot", "agent", by="admin")
    lc = FakeLauncher(link, TOKEN)
    with TestClient(create_app(users=store, agent_log_dir=tmp_path / "agent",
                               launcher=lc)) as c:
        c.post("/api/auth/login", json={"name": "bot", "password": "secret123"})
        _episode(link, mcp.url)
        _bench_state(c, lambda s: s.get("source") == "bench" and s["groups"])
        c.app.state.bench_live = SceneLive(qpos=[0.1, 0, 0.4, 1, 0, 0, 0])
        for path in ("/api/model", "/api/model/pose", "/api/model/mesh/0"):
            assert c.get(path).status_code == 403, path
        c.post("/api/auth/logout")
        c.post("/api/auth/login", json={"name": "admin", "password": "secret123"})
        assert c.get("/api/model").json()["scene"] is True


class FakeLive3(FakeLive):
    """Three monitor cameras, as RoboDojo has."""

    def snapshot(self):
        return {"status": "live", "cameras": [{"name": n, "n": 1} for n in
                                              ("cam_head", "cam_left_wrist", "cam_right_wrist")]}

    def frame(self, camera):
        return {"cam_head": TINY_JPEG, "cam_left_wrist": TINY_JPEG + b"L",
                "cam_right_wrist": TINY_JPEG + b"R"}.get(camera)


def test_mcp_observe_lists_every_monitor_camera_and_a_refusal_says_why(app, mcp):
    """hiAgent 2026-12-21: observe names all the run's cameras, its image is the first one's
    or the one ``camera`` names, and a refused act gives the reason in structuredContent.message
    and the text block."""
    from test_mcp import Mcp

    _episode(app.link, mcp.url)
    _bench_state(app, lambda s: s.get("source") == "bench" and s["groups"])
    app.app.state.bench_live = FakeLive3()
    m = Mcp(app)
    m.connect()
    obs = m.call("agent_observe")
    data = obs["structuredContent"]["data"]
    assert data["cameras"] == ["cam_head", "cam_left_wrist", "cam_right_wrist"]
    assert data["camera"] == "cam_head" and obs["content"][1]["text"] == "camera cam_head:"
    assert base64.b64decode(obs["content"][2]["data"]) == TINY_JPEG
    for cam, tail in (("cam_left_wrist", b"L"), ("cam_right_wrist", b"R")):
        obs = m.call("agent_observe", {"camera": cam})
        assert not obs["isError"] and obs["content"][1]["text"] == f"camera {cam}:"
        assert base64.b64decode(obs["content"][2]["data"]) == TINY_JPEG + tail
    assert [b["type"] for b in m.call("agent_observe", {"camera": "cam_left_wrist",
                                                         "image": False})["content"]] == ["text"]
    bad = m.call("agent_observe", {"camera": "cam_belly"})
    assert bad["isError"] and bad["structuredContent"]["code"] == "INVALID_INPUT"
    assert "cam_head, cam_left_wrist, cam_right_wrist" in bad["structuredContent"]["message"]
    assert m.call("agent_observe", {"camera": 3})["structuredContent"]["code"] == "INVALID_INPUT"
    r = m.call("agent_act", {"kind": "ee", "args": {"ee": "nope", "dx": 0.01}})
    sc = r["structuredContent"]
    assert r["isError"] and sc["code"] == "REFUSED"
    assert "takes no end effector moves" in sc["message"]
    assert "takes no end effector moves" in r["content"][0]["text"]
