"""hiUI's MCP endpoint (hiui.agent.mcp): agent actions as MCP tools over streamable HTTP."""

import base64
import threading
import time

import pytest
from fastapi.testclient import TestClient

from hiui.agent import actions as agent_mod
from hiui.agent import mcp as mcp_mod
from hiui.server import create_app

HOST = {"host": "127.0.0.1:8000"}


class Mcp:
    """A minimal MCP client over a TestClient (what hiAgent's streamable HTTP client sends)."""

    def __init__(self, c, headers=None):
        self.c = c
        self.headers = {"accept": "application/json, text/event-stream",
                        "content-type": "application/json", **HOST, **(headers or {})}
        self.sid = None
        self.n = 0

    def post(self, msg, sid=True):
        h = dict(self.headers)
        if sid and self.sid:
            h["mcp-session-id"] = self.sid
        return self.c.post("/mcp", json=msg, headers=h)

    def request(self, method, params=None):
        self.n += 1
        r = self.post({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["id"] == self.n
        return body

    def connect(self):
        r = self.post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"}}})
        assert r.status_code == 200, r.text
        self.sid = r.headers["mcp-session-id"]
        assert self.post({"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
        return r.json()["result"]

    def call(self, name, args=None):
        res = self.request("tools/call", {"name": name, "arguments": args or {}})
        assert "result" in res, res
        return res["result"]


@pytest.fixture
def g1(tmp_path):
    """The toy G1 connected for agent mode, and an MCP session to it."""
    with TestClient(create_app(agent_log_dir=tmp_path / "agent")) as c:
        r = c.post("/api/session", json={"config": "unitree_g1", "mode": "sim", "agent": True})
        assert r.status_code == 200, r.text
        m = Mcp(c)
        m.connect()
        yield c, m
        c.delete("/api/session")


def _joint_button(m):
    caps = m.call("agent_capabilities")["structuredContent"]["data"]
    return next(b for g in caps["groups"] if g["id"].startswith("joints") for b in g["buttons"])


def test_initialize_and_tools_list(g1):
    c, m = g1
    tools = m.request("tools/list")["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == ["agent_capabilities", "agent_observe", "agent_act", "agent_result",
                     "agent_stop"]
    for t in tools:
        assert t["inputSchema"]["type"] == "object"
        assert t["outputSchema"]["required"] == ["ok", "code", "message", "data", "frames"]
    ro = {t["name"]: t["annotations"]["readOnlyHint"] for t in tools}
    assert ro["agent_observe"] and not ro["agent_act"]
    assert m.request("ping")["result"] == {}


def test_initialize_answers_a_known_protocol():
    with TestClient(create_app()) as c:
        m = Mcp(c)
        r = m.post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2099-01-01"}})
        assert r.json()["result"]["protocolVersion"] == mcp_mod.DEFAULT_PROTOCOL
        r = m.post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-11-25"}})
        res = r.json()["result"]
        assert res["protocolVersion"] == "2025-11-25"
        assert res["serverInfo"]["name"] == "hiui" and "agent_capabilities" in res["instructions"]


def test_a_whole_session(g1, tmp_path):
    """capabilities → observe → act (wait) → result → stop, and the log says via mcp."""
    c, m = g1
    caps = m.call("agent_capabilities")
    sc = caps["structuredContent"]
    assert sc["ok"] and sc["code"] == "OK" and not caps["isError"]
    assert "hold" in sc["data"]["kinds"] and sc["data"]["limits"] == agent_mod.LIMITS
    assert caps["content"][0]["text"].startswith("agent_capabilities: ok")

    obs = m.call("agent_observe", {"image": False})
    d = obs["structuredContent"]["data"]
    assert d["agent_control"] and d["holder"] == agent_mod.LEASE_NAME and "groups" not in d
    assert obs["structuredContent"]["frames"] == {"base": "odom", "ee": "base"}

    b = _joint_button(m)
    act = m.call("agent_act", {"kind": b["kind"], "args": b["args"]})
    a = act["structuredContent"]["data"]
    assert act["structuredContent"]["ok"], act
    assert a["status"] == "done" and a["via"] == "mcp" and a["text"]
    assert "{" not in a["text"]           # placeholders filled in
    assert act["structuredContent"]["message"] == a["text"]

    got = m.call("agent_result", {"id": a["id"]})["structuredContent"]
    assert got["ok"] and got["data"]["id"] == a["id"]
    # The page sees the MCP action too (one runner).
    assert c.get("/api/agent/state").json()["last"]["id"] == a["id"]

    st = m.call("agent_stop")["structuredContent"]
    assert st["ok"] and st["data"] == {"stopped": None}
    import json
    lines = [json.loads(x) for f in (tmp_path / "agent").glob("*.jsonl")
             for x in f.read_text().splitlines()]
    assert [x["via"] for x in lines] == ["mcp"]


def test_act_without_wait_then_result_wait(g1):
    c, m = g1
    act = m.call("agent_act", {"kind": "hold", "wait": False})["structuredContent"]
    aid = act["data"]["id"]
    res = m.call("agent_result", {"id": aid, "wait": True})["structuredContent"]
    assert res["ok"] and res["data"]["status"] == "done"
    assert res["data"]["text"] == "holding still"


def test_bad_arguments_and_unknown_things(g1):
    c, m = g1
    r = m.call("agent_act", {"kind": "fly"})
    assert r["isError"] and r["structuredContent"]["code"] == "INVALID_INPUT"
    r = m.call("agent_act", {"kind": "hold", "speed": 3})
    assert r["isError"] and r["structuredContent"]["code"] == "INVALID_INPUT"
    r = m.call("agent_act", {"kind": "move", "args": {"dx": 0.2}})   # the toy G1 does not walk
    assert r["isError"] and r["structuredContent"]["code"] == "REFUSED"
    r = m.call("agent_result", {"id": 999})
    assert r["isError"] and r["structuredContent"]["code"] == "NOT_FOUND"
    # Unknown tool or method: JSON-RPC errors, not tool results.
    assert m.request("tools/call", {"name": "estop", "arguments": {}})["error"]["code"] == -32602
    assert m.request("resources/list")["error"]["code"] == -32601


def test_takeover_and_estop_refuse_actions(g1):
    c, m = g1
    s = c.app.state.sessions["session"]
    assert c.post("/api/takeover").status_code == 200
    assert _until(lambda: not s.agent_control)
    r = m.call("agent_act", {"kind": "hold"})
    assert r["isError"] and r["structuredContent"]["code"] == "LEASE_PREEMPTED"
    assert m.call("agent_observe", {"image": False})["structuredContent"]["data"][
        "agent_control"] is False
    # There is no tool to hand the robot back: a person does it.
    assert c.post("/api/agent/start").status_code == 200
    assert _until(lambda: s.agent_control)
    assert not m.call("agent_act", {"kind": "hold"})["isError"]
    c.post("/api/estop")
    r = m.call("agent_act", {"kind": "hold"})
    assert r["isError"] and r["structuredContent"]["code"] == "ESTOPPED"
    assert "on the page" in r["structuredContent"]["message"]


def test_one_waiting_call_at_a_time(g1):
    c, m = g1
    tools = c.app.state.mcp.tools
    assert tools._waiting.acquire()       # as if an agent_act were waiting
    try:
        r = m.call("agent_act", {"kind": "hold"})
        assert r["isError"] and r["structuredContent"]["code"] == "BUSY"
        # Observing and stopping still go through.
        assert not m.call("agent_observe", {"image": False})["isError"]
        assert not m.call("agent_stop")["isError"]
    finally:
        tools._waiting.release()


def test_busy_runner_answers_busy(g1):
    c, m = g1
    r = c.app.state.sessions["session"]
    runner = c.app.state.mcp.tools.backend.runner()
    gate = threading.Event()
    real = runner._run_hold
    runner._run_hold = lambda a: (gate.wait(5), real(a))
    try:
        first = m.call("agent_act", {"kind": "hold", "wait": False})["structuredContent"]
        r = m.call("agent_act", {"kind": "hold"})
        assert r["isError"] and r["structuredContent"]["code"] == "BUSY"
    finally:
        gate.set()
    assert m.call("agent_result", {"id": first["data"]["id"], "wait": True})[
        "structuredContent"]["ok"]


def test_no_robot(tmp_path):
    with TestClient(create_app()) as c:
        m = Mcp(c)
        m.connect()
        r = m.call("agent_observe")
        assert r["isError"] and r["structuredContent"]["code"] == "NO_ROBOT"
        r = m.call("agent_act", {"kind": "hold"})
        assert r["isError"] and r["structuredContent"]["code"] == "NO_ROBOT"


def test_observe_gives_a_camera_image(tmp_path):
    pytest.importorskip("cv2")
    pytest.importorskip("mujoco")
    with TestClient(create_app()) as c:
        r = c.post("/api/session", json={"config": "agilex_piper_mujoco", "mode": "sim",
                                         "agent": True})
        assert r.status_code == 200, r.text
        s = c.app.state.sessions["session"]
        m = Mcp(c)
        m.connect()
        st = c.get("/api/agent/state").json()
        if not st["camera"]:
            c.delete("/api/session")
            pytest.skip("agilex_piper_mujoco has no camera with frames")
        assert _until(lambda: s.latest_image(st["camera"]) is not None, 10)
        obs = m.call("agent_observe")
        kinds = [b["type"] for b in obs["content"]]
        assert kinds == ["text", "text", "image"]
        assert base64.b64decode(obs["content"][2]["data"])[:2] == b"\xff\xd8"   # JPEG
        # A camera by name; one the robot does not have is refused with the list.
        named = m.call("agent_observe", {"camera": st["camera"]})
        assert named["content"][1]["text"] == f"camera {st['camera']}:"
        bad = m.call("agent_observe", {"camera": "no_such_cam"})
        assert bad["isError"] and st["camera"] in bad["structuredContent"]["message"]
        c.delete("/api/session")


# ------------------------------------------------------------------ transport and guards


def test_session_id_is_needed(g1):
    c, m = g1
    r = m.post({"jsonrpc": "2.0", "id": 5, "method": "tools/list"}, sid=False)
    assert r.status_code == 404
    m2 = Mcp(c)
    m2.sid = "made-up"
    assert m2.post({"jsonrpc": "2.0", "id": 5, "method": "tools/list"}).status_code == 404
    # DELETE ends the session.
    h = {**HOST, "mcp-session-id": m.sid}
    assert c.delete("/mcp", headers=h).status_code == 200
    assert m.post({"jsonrpc": "2.0", "id": 6, "method": "tools/list"}).status_code == 404


def test_get_has_no_stream_and_bad_bodies(g1):
    c, m = g1
    assert c.get("/mcp", headers=HOST).status_code == 405
    r = c.post("/mcp", content=b"{nope", headers={**HOST, "content-type": "application/json"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32700
    r = m.post([{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    assert r.status_code == 400 and r.json()["error"]["code"] == -32600


@pytest.mark.parametrize("headers", [
    {"host": "evil.example:8000"},
    {"host": "127.0.0.1:8000", "origin": "http://evil.example"},
    {"host": "127.0.0.1:8000", "origin": "null"},
])
def test_dns_rebinding_is_refused(headers):
    with TestClient(create_app()) as c:
        msg = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        r = c.post("/mcp", json=msg, headers=headers)
        assert r.status_code == 403 and r.json()["code"] == "mcp_origin"
        assert c.get("/mcp", headers=headers).status_code == 403


def test_local_origins_pass():
    with TestClient(create_app()) as c:
        for h in ({"host": "localhost:8000"}, {"host": "[::1]:8000"},
                  {"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:8000"}):
            r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                     "params": {}}, headers=h)
            assert r.status_code == 200, (h, r.text)
        # A page of another origin on this machine is still another site.
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                 "params": {}},
                   headers={"host": "127.0.0.1:8000", "origin": "http://localhost:3000"})
        assert r.status_code == 403 and r.json()["code"] == "mcp_origin"


def _until(pred, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False
