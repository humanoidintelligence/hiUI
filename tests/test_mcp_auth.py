"""/mcp with accounts on: an agent account's bearer token (hiui.auth.TokenStore, hiui token)."""

import json
import logging
import os
import stat

import pytest
from fastapi.testclient import TestClient

from hiui import cli
from hiui.auth import TOKEN_PREFIX, AuthError, TokenStore, UserStore, tokens_path
from hiui.server import create_app

HOST = {"host": "127.0.0.1:8000"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18"}}


@pytest.fixture
def store(tmp_path):
    """An admin, an approved agent account ``bot``, a plain user ``alice``."""
    u = UserStore(tmp_path / "users.json")
    u.register("admin", "password1", u.setup_code)
    for name in ("bot", "alice"):
        u.register(name, "password1")
        u.approve(name)
    u.set_role("bot", "agent", by="admin")
    return u


@pytest.fixture
def tokens(store):
    return TokenStore(tokens_path(store.path))


def _post(c, msg, token=None, sid=None, **headers):
    h = {**HOST, "content-type": "application/json", **headers}
    if token is not None:
        h["authorization"] = f"Bearer {token}"
    if sid:
        h["mcp-session-id"] = sid
    return c.post("/mcp", json=msg, headers=h)


def _session(c, token):
    r = _post(c, INIT, token)
    assert r.status_code == 200, r.text
    sid = r.headers["mcp-session-id"]
    assert _post(c, {"jsonrpc": "2.0", "method": "notifications/initialized"}, token,
                 sid).status_code == 202
    return sid


def _call(c, token, sid, name, args=None):
    r = _post(c, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                  "params": {"name": name, "arguments": args or {}}}, token, sid)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_issue_stores_only_a_hash(store, tokens):
    tid, token = tokens.issue(store, "bot")
    assert token.startswith(TOKEN_PREFIX) and len(token) > 40
    text = tokens.path.read_text()
    assert token not in text and token[len(TOKEN_PREFIX):] not in text
    entry = json.loads(text)["tokens"][tid]
    assert set(entry) == {"user", "user_created", "hash", "created"}
    assert stat.S_IMODE(os.stat(tokens.path).st_mode) == 0o600
    assert tokens.user_for(store, token)["name"] == "bot"
    # Two tokens are two tokens.
    assert tokens.issue(store, "bot")[1] != token
    # list never shows the hash.
    assert all("hash" not in r for r in tokens.list(store))


@pytest.mark.parametrize("name,code", [("alice", "not_agent"), ("admin", "not_agent"),
                                       ("nobody", "no_user")])
def test_only_an_agent_account_gets_a_token(store, tokens, name, code):
    with pytest.raises(AuthError) as e:
        tokens.issue(store, name)
    assert e.value.code == code


def test_token_ends_with_the_account(store, tokens):
    _, token = tokens.issue(store, "bot")
    # No longer an agent: the token stops working (and comes back with the role).
    store.set_role("bot", "user", by="admin")
    assert tokens.user_for(store, token) is None
    store.set_role("bot", "agent", by="admin")
    assert tokens.user_for(store, token)["name"] == "bot"
    # Deleted, then a new account of the same name: the old token is not its.
    store.delete("bot", by="admin")
    assert tokens.user_for(store, token) is None
    store.register("bot", "password2")
    store.approve("bot")
    store.set_role("bot", "agent", by="admin")
    assert tokens.user_for(store, token) is None
    assert [r["valid"] for r in tokens.list(store)] == [False]


def test_not_approved_account_token_fails(store, tokens):
    _, token = tokens.issue(store, "bot")
    store._data["users"]["bot"]["approved"] = False     # as if disabled
    assert tokens.user_for(store, token) is None


def test_revoke_one_or_all(store, tokens):
    t1, tok1 = tokens.issue(store, "bot")
    t2, tok2 = tokens.issue(store, "bot")
    assert tokens.revoke(t1) == [t1]
    assert tokens.user_for(store, tok1) is None
    assert tokens.user_for(store, tok2)["name"] == "bot"
    assert tokens.revoke(user="bot") == [t2]
    assert tokens.user_for(store, tok2) is None
    assert tokens.revoke("nope") == []


def test_server_sees_a_revoke_made_by_another_process(store, tokens):
    """The CLI writes the file; the server's own TokenStore reads it again."""
    server_side = TokenStore(tokens.path)
    tid, token = tokens.issue(store, "bot")
    assert server_side.user_for(store, token)["name"] == "bot"
    TokenStore(tokens.path).revoke(tid)
    assert server_side.user_for(store, token) is None


# ------------------------------------------------------------------ over HTTP


def test_mcp_with_and_without_tokens(store, tokens, tmp_path):
    _, good = tokens.issue(store, "bot")
    with TestClient(create_app(users=store, agent_log_dir=tmp_path / "agent")) as c:
        # The agent's actions need a robot: a person connects one (admin cookie).
        assert c.post("/api/auth/login", json={"name": "admin", "password": "password1"}
                      ).status_code == 200
        r = c.post("/api/session", json={"config": "unitree_g1", "mode": "sim", "agent": True})
        assert r.status_code == 200, r.text
        c.post("/api/auth/logout")
        c.cookies.clear()

        sid = _session(c, good)
        res = _call(c, good, sid, "agent_act", {"kind": "hold"})
        assert res["structuredContent"]["ok"], res
        assert res["structuredContent"]["data"]["via"] == "mcp"

        # No token, a wrong one, a malformed header, a plain user's (none can be issued: a
        # token string that was never issued), a revoked one: the same 401.
        answers = []
        for h in ({}, {"authorization": "Bearer " + TOKEN_PREFIX + "x" * 43},
                  {"authorization": "Basic Ym90OnBhc3N3b3JkMQ=="},
                  {"authorization": "Bearer"}, {"authorization": good}):
            r = c.post("/mcp", json=INIT, headers={**HOST, **h})
            answers.append((r.status_code, r.json(), r.headers.get("www-authenticate")))
        tokens.revoke(user="bot")
        r = _post(c, INIT, good)
        answers.append((r.status_code, r.json(), r.headers.get("www-authenticate")))
        assert all(a == answers[0] for a in answers), answers
        assert answers[0][0] == 401 and answers[0][1]["code"] == "mcp_token"
        assert answers[0][2].startswith("Bearer")
        # The revoked token's open session is refused too (every request is checked).
        r = _post(c, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, good, sid)
        assert r.status_code == 401
        # Close the sim (a person's request: log in again), or it outlives the test.
        c.post("/api/auth/login", json={"name": "admin", "password": "password1"})
        assert c.delete("/api/session").status_code == 200


def test_a_cookie_is_not_a_token(store, tokens):
    """A logged-in browser (even the agent account's) cannot use /mcp with its cookie."""
    with TestClient(create_app(users=store)) as c:
        for name in ("bot", "admin"):
            assert c.post("/api/auth/login", json={"name": name, "password": "password1"}
                          ).status_code == 200
            assert c.post("/mcp", json=INIT, headers=HOST).status_code == 401


def test_a_plain_users_token_is_refused(store, tokens):
    """A token issued while the account was an agent stops when it becomes a user."""
    _, token = tokens.issue(store, "bot")
    store.set_role("bot", "user", by="admin")
    with TestClient(create_app(users=store)) as c:
        assert _post(c, INIT, token).status_code == 401


def test_session_ids_belong_to_their_account(store, tokens):
    store.register("bot2", "password1")
    store.approve("bot2")
    store.set_role("bot2", "agent", by="admin")
    _, t1 = tokens.issue(store, "bot")
    _, t2 = tokens.issue(store, "bot2")
    with TestClient(create_app(users=store)) as c:
        sid = _session(c, t1)
        r = _post(c, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, t2, sid)
        assert r.status_code == 404      # bot's session is unknown to bot2


def test_the_tools_reach_no_more_than_agent_api(store, tokens):
    """No tool hands the robot back, ends an episode, or connects a robot."""
    from hiui.agent.mcp import TOOLS
    assert {t["name"] for t in TOOLS} == {"agent_capabilities", "agent_observe", "agent_act",
                                         "agent_result", "agent_stop"}
    _, token = tokens.issue(store, "bot")
    with TestClient(create_app(users=store)) as c:
        sid = _session(c, token)
        r = _post(c, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                      "params": {"name": "agent_start", "arguments": {}}}, token, sid)
        assert r.json()["error"]["code"] == -32602


def test_token_is_in_no_log_or_answer(store, tokens, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    _, token = tokens.issue(store, "bot")
    secret = token[len(TOKEN_PREFIX):]
    seen = []
    with TestClient(create_app(users=store, agent_log_dir=tmp_path / "agent")) as c:
        c.post("/api/auth/login", json={"name": "admin", "password": "password1"})
        c.post("/api/session", json={"config": "unitree_g1", "mode": "sim", "agent": True})
        seen += [c.get(p).text for p in ("/api/auth/users", "/api/auth/me", "/api/agent/state")]
        c.post("/api/auth/logout")
        c.cookies.clear()
        sid = _session(c, token)
        for name, args in (("agent_act", {"kind": "hold"}), ("agent_act", {"kind": "fly"}),
                           ("agent_observe", {"image": False}), ("agent_capabilities", {})):
            seen.append(json.dumps(_call(c, token, sid, name, args)))
        seen.append(_post(c, INIT, token + "x").text)
        c.post("/api/auth/login", json={"name": "admin", "password": "password1"})
        assert c.delete("/api/session").status_code == 200
    files = [p.read_text() for p in tmp_path.rglob("*") if p.is_file()]
    for text in seen + files + [caplog.text]:
        assert secret not in text


@pytest.mark.parametrize("host,ok", [("127.0.0.1:8600", True), ("192.168.1.20:8600", True),
                                     ("robot.local:8600", True), ("evil.example:8600", False)])
def test_listening_address_is_a_good_host(store, tokens, host, ok):
    _, token = tokens.issue(store, "bot")
    app = create_app(users=store, mcp_hosts=("192.168.1.20", "robot.local"))
    with TestClient(app) as c:
        r = c.post("/mcp", json=INIT, headers={"host": host,
                                               "authorization": f"Bearer {token}"})
        assert (r.status_code == 200) is ok, r.text
        if not ok:
            assert r.json()["code"] == "mcp_origin"
        # A browser page of another origin is refused even with the token.
        r = c.post("/mcp", json=INIT, headers={"host": host, "origin": "http://evil.example",
                                               "authorization": f"Bearer {token}"})
        assert r.status_code == 403
        # The server's own page origin passes.
        r = c.post("/mcp", json=INIT, headers={"host": host, "origin": f"http://{host}",
                                               "authorization": f"Bearer {token}"})
        assert (r.status_code == 200) is ok


def test_mcp_hosts_from_the_listening_address(monkeypatch):
    monkeypatch.setattr(cli, "lan_address", lambda: "10.0.0.5")
    monkeypatch.setattr(cli.socket, "gethostname", lambda: "Lab-PC")
    assert cli.mcp_hosts("127.0.0.1", []) == ()
    assert cli.mcp_hosts("192.168.1.20", ["Tunnel.example"]) == ("tunnel.example",
                                                                "192.168.1.20")
    assert cli.mcp_hosts("0.0.0.0", []) == ("10.0.0.5", "lab-pc")


# ------------------------------------------------------------------ hiui token


def test_cli_issue_list_revoke(store, capsys):
    path = str(store.path)
    assert cli.main(["token", "--users", path, "issue", "bot"]) == 0
    out = capsys.readouterr().out
    token = next(w for w in out.split() if w.startswith(TOKEN_PREFIX))
    assert "Authorization: Bearer <token>" in out
    tokens = TokenStore(tokens_path(store.path))
    assert tokens.user_for(UserStore(store.path), token)["name"] == "bot"
    assert cli.main(["token", "--users", path, "list"]) == 0
    listing = capsys.readouterr().out
    assert "bot" in listing and "valid" in listing and token not in listing
    tid = listing.split()[0]
    assert cli.main(["token", "--users", path, "revoke", tid]) == 0
    assert tokens.user_for(UserStore(store.path), token) is None
    assert cli.main(["token", "--users", path, "revoke", tid]) == 1
    assert cli.main(["token", "--users", path, "issue", "alice"]) == 1
    assert TOKEN_PREFIX not in capsys.readouterr().out
