"""The home page's panel registry (web/panels.js): every panel id has a label in both languages,
the page loads it before app.js, and app.js builds its tiles from it."""

import re
from pathlib import Path

from test_i18n import _tables

WEB = Path(__file__).resolve().parents[1] / "src" / "hiui" / "web"
IDS = ["3d", "camera", "depth", "force", "readings"]  # the ids presets.yaml's ui.hide uses


def _read(name):
    return (WEB / name).read_text(encoding="utf-8")


def _panels():
    """(id, label key) for each PANELS entry, in order."""
    js = _read("panels.js")
    block = js[js.index("const PANELS = ["):]
    block = block[:block.index("];")]
    return re.findall(r'\{ id: "([\w]+)", label: "([\w.]+)"', block)


def test_panel_ids_are_the_agreed_ones():
    panels = _panels()
    assert [p for p, _ in panels] == IDS
    js = _read("panels.js")
    assert 'const IDS = ["3d", "camera", "depth", "force", "readings"];' in js


def test_every_panel_has_a_label_in_both_languages():
    t = _tables()
    for pid, key in _panels():
        assert key == f"panel.{pid}"
        for lang in ("zh", "en"):
            assert t[lang].get(key, "").strip(), (lang, key)
    # Strings panels.js and the panels menu use.
    for key in ("panel.menu", "panel.n_hidden", "panel.show", "panel.main", "panel.readings_none"):
        assert key in t["zh"] and key in t["en"], key


def test_loaded_before_app_js():
    html = _read("index.html")
    assert html.index('src="/static/panels.js"') < html.index('src="/static/app.js"')
    assert "window.HiPanels = {" in _read("panels.js")


def test_tiles_come_from_the_registry():
    js = _read("app.js")
    keys = js[js.index("function tileKeys()"):js.index("function buildOvTiles()")]
    assert "ovLayout().shown" in keys
    assert "HiPanels.layout(" in js[js.index("function ovLayout()"):js.index("function tileKeys()")]
    # The defaults are the server's ui (presets.yaml); no per-config rule in the page.
    assert "const sessionUi = (s) => (s.ui &&" in js and "featuredSession" not in js
    # A hidden panel can be turned back on: the panels button is in every robot's stage caption.
    stage = js[js.index("function renderStage()"):js.index("function thumbShow(")]
    assert "if (S.session) cap.append(panelsButton());" in stage


def test_layout_is_saved_per_config():
    js = _read("panels.js")
    assert 'const KEY = "hiui.layout.";' in js
    assert "localStorage.getItem(KEY + config)" in js and "localStorage.setItem(KEY + config" in js
    # Cameras by role: head, scene, wrist, then the rest.
    assert 'const ROLE_ORDER = ["head", "scene", "wrist"];' in js
