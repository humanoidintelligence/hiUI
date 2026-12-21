"""The en err.* / alert.* entries in web/i18n.js, filled with the backend's args, equal the
backend's English text; the zh entries use no placeholder the backend does not send."""

import pytest
from fastapi.testclient import TestClient
from test_i18n import PLACEHOLDER, _tables

from hiui import auth
from hiui.robot import monitor
from hiui.auth import AuthError, UserStore
from hiui.server import create_app

PW = "correct horse"


def _fill(template, args):
    """window.t's substitution, but a placeholder with no arg is an error (KeyError)."""
    return PLACEHOLDER.sub(lambda m: str(args[m.group(1)]), template)


@pytest.fixture(scope="module")
def tables():
    return _tables()


def _check(tables, key, args, english):
    assert _fill(tables["en"][key], args) == english, key
    _fill(tables["zh"][key], args)


# ------------------------------------------------------------------ alerts

def _every_alert():
    snap = {"control_hz": 50.0, "loop_hz": 30.0, "obs_age": 1.5, "error": "boom",
            "estopped": True, "lease_note": "preempted by x",
            "sources": {"body": {"age": 0.2, "seq": 3}}}
    cur = {"battery": {"soc": 15.0}, "joint_temperature": {"left_knee": 72.0, "a": None},
           "board_temperature": {"main": 65.0}, "joint_faults": {"left_knee": 0x21},
           "fault": "damped", "audit": {"refused": 3, "last_refusal": {"reason": "busy"}},
           "safety": {"sim_check": {"rejected": 2, "errors": 0, "failures_in_row": 3,
                                    "last_reason": "self collision"}}}
    prev = {"audit": {"refused": 1}, "safety": {"sim_check": {"rejected": 1, "errors": 0}}}
    return monitor.alerts(snap, cur, prev, monitor.limits(50.0), {"body": 2.3})


def test_every_alert_kind_matches_the_backend_text(tables):
    out = _every_alert()
    kinds = {a["key"].split(":")[0] for a in out}
    want = {k.split(".", 1)[1] for k in tables["en"] if k.startswith("alert.")}
    assert kinds == want
    for a in out:
        _check(tables, "alert." + a["key"].split(":")[0], a["args"], a["text"])


# ------------------------------------------------------------------ account errors

def _raised(fn, *args):
    with pytest.raises(AuthError) as e:
        fn(*args)
    return e.value


def _every_auth_error(store):
    errs = [_raised(store.register, "bad name!", PW),
            _raised(store.register, "alice", "short"),
            _raised(store.register, "alice", PW, "wrong")]
    store.register("alice", PW, store.setup_code)
    errs.append(_raised(store.register, "ALICE", PW))
    store.register("bob", PW)
    errs += [_raised(store.login, "bob", PW),
             _raised(store.approve, "nobody"),
             _raised(store.delete, "alice", "alice")]
    for _ in range(auth.MAX_FAILS):
        errs.append(_raised(store.login, "carol", "wrong password"))
    errs.append(_raised(store.login, "carol", "wrong password"))
    return errs


def test_every_auth_error_matches_the_backend_text(tables, tmp_path):
    errs = _every_auth_error(UserStore(tmp_path / "users.json"))
    assert {e.code for e in errs} == {"bad_name", "short_password", "setup_code", "name_taken",
                                      "pending", "no_user", "delete_self", "bad_login",
                                      "rate_limited"}
    for e in errs:
        _check(tables, "err." + e.code, e.params, str(e))


def test_server_errors_match_the_backend_text(tables, tmp_path):
    store = UserStore(tmp_path / "users.json")
    store.register("alice", PW, store.setup_code)
    store.register("bob", PW)
    store.approve("bob")
    with TestClient(create_app(users=store)) as c:
        got = [c.get("/api/configs")]
        c.post("/api/auth/login", json={"name": "bob", "password": PW})
        got.append(c.get("/api/auth/users"))
    assert [r.status_code for r in got] == [401, 403]
    for r in got:
        body = r.json()
        _check(tables, "err." + body["code"], body["args"], body["detail"])
    assert [r.json()["code"] for r in got] == ["login_required", "admin_only"]


def test_fill_rejects_a_missing_arg():
    with pytest.raises(KeyError):
        _fill("Battery {soc}%", {})
    assert _fill("Battery {soc}%", {"soc": 7}) == "Battery 7%"
