"""Data page back end: dataset files with Range, containment, the list, login and the token."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from hiui.auth import UserStore
from hiui.cli import loopback_url
from hiui.data.datasets import DataRoot
from hiui.server import create_app

PW = "correct horse"
NAME = "20260101-000000_wave_0000"
BLOB = bytes(range(100))
FILE = f"/datasets/local/{NAME}/resolve/main/data/blob.bin"
TOKEN = "secret-token"


@pytest.fixture
def root(tmp_path):
    ds = tmp_path / "data" / NAME
    (ds / "meta").mkdir(parents=True)
    (ds / "data").mkdir()
    (ds / "meta" / "info.json").write_text(json.dumps({
        "codebase_version": "v3.0", "robot_type": "unitree_g1", "total_episodes": 2,
        "total_frames": 120, "fps": 30,
        "features": {"observation.state": {"dtype": "float32"},
                     "observation.images.head": {"dtype": "video"}}}))
    (ds / "meta" / "qc.jsonl").write_text("\n".join(json.dumps(x) for x in (
        {"episode_index": 0, "verdict": "PASS", "source": "auto", "flags": []},
        {"episode_index": 1, "verdict": "FAIL", "source": "auto", "flags": ["a", "b"]},
        {"episode_index": 1, "verdict": "PASS", "source": "human"})) + "\nnot json\n")
    (ds / "data" / "blob.bin").write_bytes(BLOB)
    (tmp_path / "secret.txt").write_text("outside")
    (ds / "data" / "out.txt").symlink_to(tmp_path / "secret.txt")
    (tmp_path / "data" / "linked").symlink_to(tmp_path)  # a dataset-shaped link out of the root
    return tmp_path / "data"


def _client(root, visualizer=None, users=None, **kw):
    app = create_app(users=users, data=DataRoot(root), visualizer=visualizer)
    return TestClient(app, **kw)


@pytest.fixture
def client(root):
    with _client(root) as c:
        yield c


def test_full_file(client):
    r = client.get(FILE)
    assert r.status_code == 200 and r.content == BLOB
    assert r.headers["accept-ranges"] == "bytes"
    assert client.head(FILE).status_code == 200


def test_partial_range(client):
    r = client.get(FILE, headers={"Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == BLOB[10:20]
    assert r.headers["content-range"] == "bytes 10-19/100"


def test_suffix_range(client):
    r = client.get(FILE, headers={"Range": "bytes=-5"})
    assert r.status_code == 206 and r.content == BLOB[-5:]
    assert r.headers["content-range"] == "bytes 95-99/100"


def test_unsatisfiable_range(client):
    r = client.get(FILE, headers={"Range": "bytes=500-600"})
    assert r.status_code == 416
    # RFC 9110 form; Starlette before 1.0 leaves out "bytes ".
    assert r.headers["content-range"] in ("bytes */100", "*/100")


def test_dotdot_is_refused(client):
    base = f"/datasets/local/{NAME}/resolve/main/"
    for rel in ("../../secret.txt", "data/../../../secret.txt", "%2e%2e/%2e%2e/secret.txt",
                "/etc/passwd"):
        assert client.get(base + rel).status_code == 404, rel
    # Not a direct child of the root.
    assert client.get(f"/datasets/local/{NAME}%2F..%2Fdata/resolve/main/meta/info.json"
                      ).status_code == 404
    assert client.get("/datasets/local/../resolve/main/x").status_code == 404


def test_symlink_out_of_the_root_is_refused(client, root):
    assert client.get(f"/datasets/local/{NAME}/resolve/main/data/out.txt").status_code == 404
    assert client.get("/datasets/local/linked/resolve/main/secret.txt").status_code == 404
    assert DataRoot(root).dataset("linked") is None


def test_other_org_revision_and_missing_file(client):
    assert client.get(f"/datasets/other/{NAME}/resolve/main/data/blob.bin").status_code == 404
    assert client.get(f"/datasets/local/{NAME}/resolve/dev/data/blob.bin").status_code == 404
    assert client.get(f"/datasets/local/{NAME}/resolve/main/data/none.bin").status_code == 404
    assert client.get(f"/datasets/local/{NAME}/resolve/main/data").status_code == 404  # a dir


def test_datasets_list(client):
    body = client.get("/api/datasets").json()
    assert body["configured"] is True and body["viz"] is False
    [ds] = body["datasets"]  # the symlinked "linked" is not listed
    assert ds["name"] == NAME
    assert (ds["frames"], ds["fps"], ds["robot_type"], ds["episodes"]) == (120, 30, "unitree_g1", 2)
    assert ds["videos"] == ["observation.images.head"]
    assert ds["qc"]["counts"] == {"PASS": 2, "FAIL": 0, "UNREVIEWED": 0}  # human PASS wins
    assert [e["flags"] for e in ds["qc"]["episodes"]] == [0, 2]


def test_datasets_list_without_a_data_root():
    with TestClient(create_app()) as c:
        assert c.get("/api/datasets").json() == {"configured": False, "viz": False,
                                                 "datasets": []}
        assert c.get(FILE).status_code == 404


def test_login_on_and_off(root, tmp_path):
    viz = SimpleNamespace(token=TOKEN, url=None)
    paths = ("/api/datasets", FILE, "/datasets", "/viz", "/viz/local/x/episode_0")
    with _client(root, viz) as c:  # no accounts: nothing asks for a login
        assert c.get("/api/datasets").status_code == 200
        assert c.get(FILE).status_code == 200
        assert c.get("/viz").status_code == 503
    store = UserStore(tmp_path / "users.json")
    with _client(root, viz, store) as c:
        for p in paths:
            r = c.get(p)
            assert r.status_code == 401 and r.json()["code"] == "login_required", p
        assert c.post("/api/auth/register", json={"name": "alice", "password": PW,
                                                  "setup_code": store.setup_code}).status_code == 200
        assert c.post("/api/auth/login", json={"name": "alice", "password": PW}).status_code == 200
        assert c.get("/api/datasets").status_code == 200
        assert c.get(FILE).status_code == 200
        assert c.get("/viz").status_code == 503  # logged in: the not-configured page


@pytest.mark.parametrize("addr", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
def test_token_accepted_from_loopback(root, tmp_path, addr):
    viz = SimpleNamespace(token=TOKEN, url=None)
    with _client(root, viz, UserStore(tmp_path / "u.json"), client=(addr, 5000)) as c:
        assert c.get(FILE).status_code == 401
        assert c.get(FILE, headers={"X-HiUI-Token": TOKEN}).status_code == 200
        assert c.get(FILE, headers={"X-HiUI-Token": "wrong"}).status_code == 401
        # The token opens dataset files only.
        assert c.get("/api/datasets", headers={"X-HiUI-Token": TOKEN}).status_code == 401
        assert c.get("/api/configs", headers={"X-HiUI-Token": TOKEN}).status_code == 401


def test_token_accepted_from_the_servers_own_address(root, tmp_path):
    # --host 192.168.1.20: the visualizer's server reaches hiUI on that address.
    viz = SimpleNamespace(token=TOKEN, url=None)
    with _client(root, viz, UserStore(tmp_path / "u.json"), base_url="http://192.168.1.20:8600",
                 client=("192.168.1.20", 5000)) as c:
        assert c.get(FILE, headers={"X-HiUI-Token": TOKEN}).status_code == 200
        assert c.get(FILE, headers={"X-HiUI-Token": "wrong"}).status_code == 401


def test_token_refused_from_another_address(root, tmp_path):
    viz = SimpleNamespace(token=TOKEN, url=None)
    with _client(root, viz, UserStore(tmp_path / "u.json"), base_url="http://192.168.1.20:8600",
                 client=("192.168.1.77", 5000)) as c:
        assert c.get(FILE, headers={"X-HiUI-Token": TOKEN}).status_code == 401


def test_token_refused_without_a_visualizer(root, tmp_path):
    with _client(root, None, UserStore(tmp_path / "u.json"), client=("127.0.0.1", 5000)) as c:
        assert c.get(FILE, headers={"X-HiUI-Token": TOKEN}).status_code == 401
        assert c.get(FILE, headers={"X-HiUI-Token": ""}).status_code == 401


def test_viz_not_configured_message(client):
    r = client.get("/viz")
    assert r.status_code == 503 and "without --viz" in r.text
    assert "without --viz" in client.get("/viz/local/x/episode_0").text


def test_viz_build_dir_without_server(root, tmp_path):
    from hiui.data.viz import Visualizer
    viz = Visualizer(tmp_path / "nobuild", "http://127.0.0.1:1/datasets")
    with _client(root, viz) as c:
        r = c.get("/viz")
        assert r.status_code == 503 and "server.js" in r.text


@pytest.mark.parametrize("host,url", [
    ("127.0.0.1", "http://127.0.0.1:8600"),
    ("0.0.0.0", "http://127.0.0.1:8600"),
    ("::1", "http://[::1]:8600"),
    ("::", "http://[::1]:8600"),
    ("192.168.1.20", "http://192.168.1.20:8600"),
])
def test_loopback_url(host, url):
    assert loopback_url(host, 8600) == url
