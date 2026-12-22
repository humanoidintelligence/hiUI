"""Per-config choices in presets.yaml (hiui.presets): the shipped file, missing items, a bad
file's error, ``HIUI_PRESETS`` merged over the shipped one, and the API fields they give."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hiui import presets
from hiui.server import create_app


@pytest.fixture(autouse=True)
def _no_own_presets(monkeypatch):
    monkeypatch.delenv(presets.ENV, raising=False)


def _own(tmp_path: Path, monkeypatch, text: str) -> Path:
    f = tmp_path / "presets.yaml"
    f.write_text(text, encoding="utf-8")
    monkeypatch.setenv(presets.ENV, str(f))
    return f


def test_shipped_file_has_the_picker_choices():
    p = presets.load()
    feat = {n: e["featured"] for n, e in p["configs"].items() if e.get("featured")}
    # The order is the picker's (arms, two arms, the humanoid, the dog right after it, the toy).
    assert list(feat.items()) == [
        ("franka_fr3_hand_mujoco_ik", "arm"), ("franka_fr3_droid", "arm"),
        ("agilex_piper_dual_mujoco_ik", "bimanual"), ("agilex_piper_dual_mujoco", "bimanual"),
        ("unitree_g1_dex3_mujoco", "humanoid"), ("unitree_go2_mujoco", "dog"),
        ("pollen_microduck_mujoco", "toy")]
    assert presets.default_motion("unitree_g1_dex3_mujoco", p) == "g1_sonic_dex3"
    assert presets.default_motion("unitree_go2_mujoco", p) == "unitree_go2_loco"
    assert presets.default_motion("pollen_microduck_mujoco", p) == "pollen_microduck_loco"
    assert presets.glyph("pollen-microduck", p) == "🧸"
    assert presets.bench_featured(p) == ["libero", "robodojo", "locomanilab"]
    # A featured config shows colour only (2026-12-20 / 21 user).
    assert presets.ui("unitree_g1_dex3_mujoco", True, p) == {"hide": ["depth", "force"]}


def test_missing_items_follow_the_automatic_rules():
    p = presets.load()
    assert presets.default_motion("unitree_g1", p) is None
    assert presets.glyph("unitree-g1", p) is None and presets.glyph(None, p) is None
    assert presets.ui("unitree_g1", False, p) == {}
    # An empty file is fine: nothing featured, no glyphs, no benchmarks featured.
    empty = presets.check(None, "empty.yaml")
    assert presets.featured_configs({"franka_fr3_droid"}, empty) == {}
    assert presets.bench_featured(empty) == [] and presets.ui("x", True, empty) == {}


def test_featured_takes_the_first_shipped_config_per_category():
    p = presets.load()
    assert presets.featured_configs({"franka_fr3_droid", "agilex_piper_dual_mujoco"}, p) == {
        "franka_fr3_droid": "arm", "agilex_piper_dual_mujoco": "bimanual"}
    got = presets.featured_configs({"franka_fr3_droid", "franka_fr3_hand_mujoco_ik"}, p)
    assert got == {"franka_fr3_hand_mujoco_ik": "arm"}


@pytest.mark.parametrize("text, words", [
    ("configs: [a, b\n", ["not valid YAML", "line"]),
    ("configs: {x: {featured: arm, colour: red}}\n", ["configs.x", "unknown key 'colour'"]),
    ("robotz: {}\n", ["unknown key 'robotz'"]),
    ("configs: {x: {ui: {hide: depth}}}\n", ["configs.x.ui.hide", "a list"]),
    ("configs: {x: {featured: 3}}\n", ["configs.x.featured", "a name"]),
    ("bench: {featured: libero}\n", ["bench.featured", "a list"]),
    ("- a\n- b\n", ["a mapping"]),
])
def test_a_bad_file_says_where(tmp_path, monkeypatch, text, words):
    f = _own(tmp_path, monkeypatch, text)
    with pytest.raises(presets.PresetsError) as e:
        presets.load()
    msg = str(e.value)
    assert str(f) in msg
    for w in words:
        assert w in msg, msg


def test_a_missing_own_file_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv(presets.ENV, str(tmp_path / "nope.yaml"))
    with pytest.raises(presets.PresetsError, match="nope.yaml: cannot read it"):
        presets.load()


def test_own_file_merges_over_the_shipped_one(tmp_path, monkeypatch):
    _own(tmp_path, monkeypatch, """
configs:
  unitree_g1_dex3_mujoco: {default_motion: g1_unitree_loco, ui: {main_camera: head}}
  my_arm: {featured: arm2, ui: {hide: [force]}}
featured_ui: {hide: [depth]}
robots:
  unitree-g1: {glyph: "🦿"}
bench:
  featured: [robodojo]
""")
    p = presets.load()
    g1 = p["configs"]["unitree_g1_dex3_mujoco"]
    assert g1 == {"featured": "humanoid", "default_motion": "g1_unitree_loco",
                  "ui": {"main_camera": "head"}}
    assert presets.ui("unitree_g1_dex3_mujoco", True, p) == {"hide": ["depth"],
                                                             "main_camera": "head"}
    # A config's own hide wins over featured_ui's.
    assert presets.ui("my_arm", True, p) == {"hide": ["force"]}
    assert presets.featured_order(p)[-1] == "my_arm"
    assert presets.glyph("unitree-g1", p) == "🦿" and presets.glyph("pollen-microduck", p) == "🧸"
    assert presets.bench_featured(p) == ["robodojo"]


def test_an_edited_own_file_is_read_again(tmp_path, monkeypatch):
    f = _own(tmp_path, monkeypatch, "bench: {featured: [libero]}\n")
    assert presets.bench_featured() == ["libero"]
    f.write_text("bench: {featured: [locomanilab, libero]}\n", encoding="utf-8")
    assert presets.bench_featured() == ["locomanilab", "libero"]


def test_configs_and_session_give_ui_and_glyph(tmp_path, monkeypatch):
    with TestClient(create_app()) as c:
        listed = {x["name"]: x for x in c.get("/api/configs").json()}
        for name, x in listed.items():
            assert ("ui" in x) and isinstance(x["ui"], dict), name
            assert x["ui"] == ({"hide": ["depth", "force"]} if x["featured"] else {}), name
        if "pollen_microduck_mujoco" in listed and "error" not in listed["pollen_microduck_mujoco"]:
            assert listed["pollen_microduck_mujoco"]["glyph"] == "🧸"
        assert listed["unitree_g1"]["glyph"] is None
        r = c.post("/api/session", json={"config": "unitree_g1", "mode": "sim"})
        assert r.status_code == 200, r.text
        assert r.json()["ui"] == {}
        assert c.get("/api/session").json()["ui"] == {}
        # HIUI_PRESETS is read on every request: the session's ui follows an edited file.
        _own(tmp_path, monkeypatch, "configs: {unitree_g1: {ui: {hide: [3d], main_camera: head}}}\n")
        assert c.get("/api/session").json()["ui"] == {"hide": ["3d"], "main_camera": "head"}
        c.delete("/api/session")


def test_session_ui_of_a_motion_control_is_its_base(monkeypatch):
    """A featured config's motion control (G1 Dex3 with SONIC) hides what its base hides."""
    import hiui.server as srv

    index = {"unitree_g1_dex3_mujoco": [{"id": "g1_sonic_dex3"}]}
    monkeypatch.setattr(srv, "_motion_index", lambda: index)
    monkeypatch.setattr(srv, "_picker_refs",
                        lambda: (("unitree_g1_dex3_mujoco", "unitree_g1_dex3_mujoco"),))
    assert srv._session_ui("g1_sonic_dex3") == {"hide": ["depth", "force"]}
    assert srv._session_ui("unitree_g1_dex3_mujoco") == {"hide": ["depth", "force"]}
    assert srv._session_ui("unitree_g1") == {}


def test_bench_catalog_gives_featured(tmp_path, monkeypatch):
    from hiui.bench import run as benchrun

    monkeypatch.setenv("HIUI_HIBENCH", str(tmp_path / "no-hibench"))
    lc = benchrun.Launcher(tmp_path / "results", live_dir=None)
    with TestClient(create_app(launcher=lc)) as c:
        info = c.get("/api/bench/catalog").json()
    # No hibench here: no cards, the Featured order still comes with them.
    assert info["available"] is False
    assert info["featured"] == ["libero", "robodojo", "locomanilab"]


def test_wheel_ships_presets_yaml():
    text = Path(__file__).resolve().parents[1].joinpath("pyproject.toml").read_text()
    assert '"presets.yaml"' in text
    assert presets.PACKAGED.is_file()
