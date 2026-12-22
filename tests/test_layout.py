"""Page layout in web/index.html: side-nav order, overview panel order, page names."""

import re
from html.parser import HTMLParser
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "src" / "hiui" / "web"


def _read(name):
    return (WEB / name).read_text(encoding="utf-8")


class _Collect(HTMLParser):
    """Nav links in document order, the overview page's panels in document order, and its
    columns: for each `.ov-col`, its class and the panels in it. A panel is named by its id or
    the data-i18n key of its heading."""

    def __init__(self):
        super().__init__()
        self.nav, self.ov, self.cols = [], [], []
        self._in_nav = self._in_ov = self._in_page = False
        self._panel = None  # (name, depth) of the open panel
        self._depth = 0  # open <div>s inside the grid

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if tag == "nav" and a.get("id") == "sidenav":
            self._in_nav = True
        if self._in_nav and tag == "a" and "data-page" in a:
            self.nav.append(a["data-page"])
        if tag == "section":
            self._in_page = a.get("id") == "page-overview"
        if "grid-ov" in cls and self._in_page:
            self._in_ov = True
            return
        if not self._in_ov:
            return
        if tag == "div":
            self._depth += 1
            if "ov-col" in cls:
                self.cols.append(([c for c in cls if c != "ov-col"], []))
            if "panel" in cls and self._panel is None:
                self._panel = [a.get("id"), self._depth]
                if a.get("id"):
                    self._add(a["id"])
        if tag == "h3" and "data-i18n" in a and self._panel and not self._panel[0]:
            self._panel[0] = a["data-i18n"]
            self._add(a["data-i18n"])

    def _add(self, name):
        self.ov.append(name)
        if self.cols:
            self.cols[-1][1].append(name)

    def handle_endtag(self, tag):
        if tag == "nav":
            self._in_nav = False
        if tag == "section":
            self._in_ov = False
        if self._in_ov and tag == "div":
            if self._panel and self._panel[1] == self._depth:
                self._panel = None
            self._depth -= 1


def _collect():
    p = _Collect()
    p.feed(_read("index.html"))
    return p


def test_nav_order_info_under_overview():
    assert _collect().nav == [
        "overview", "info", "skills", "cameras", "joints", "motion", "agent", "bench", "log"]


def test_agent_is_in_the_side_nav_not_the_robot_menu():
    # User 2026-12-17: agent mode is the side nav item above hiBench, not in the robot menu.
    html = _read("index.html")
    nav = html[html.index('id="sidenav"'):html.index("</nav>")]
    assert nav.index('data-page="agent"') < nav.index('data-page="bench"')
    menu = html[html.index('id="connect-menu"'):]
    menu = menu[:menu.index("</div>")]
    assert "agent" not in menu
    assert 'id="ag-reconnect-ik"' in html


def test_home_stage_and_side_column():
    # The home page ("overview") is the media region: a wide stage with a right-side column that
    # holds the camera rail on top and one info card below it: base attitude, then the joints UI
    # (2026-11-28: no part chips or position bars). The robot facts box lives on the Info page.
    html = _read("index.html")
    ov = html[html.index('id="page-overview"'):]
    ov = ov[:ov.index("</section>")]
    assert 'id="ov-stage"' in ov and 'id="ov-rail"' in ov
    # The side column follows the stage; the rail sits above the merged info panel within it.
    assert ov.index('class="ov-stage"') < ov.index('class="ov-side"')
    assert ov.index('class="ov-rail"') < ov.index('class="panel ov-info"')
    info = ov[ov.index('class="panel ov-info"'):]
    assert 'data-i18n="ov.attitude"' in info and 'id="ov-jhost"' in info
    assert info.index('data-i18n="ov.attitude"') < info.index('id="ov-jhost"')
    for gone in ('id="ov-parts"', 'id="ov-bars"', 'data-i18n="ov.parts"'):
        assert gone not in info, gone
    assert "ov-facts" not in ov  # the facts box moved to Info


def test_home_reset_view_sits_in_the_stage_caption():
    # The 3D view's reset-view button: at the end of the stage caption on the home page, the
    # scene's own corner button hidden there (it stays on the Info page's 3D view).
    js, css = _read("app.js"), _read("app.css")
    cap = js[js.index('const cap = el("div", "ov-stage-cap");'):]
    cap = cap[:cap.index("stage.classList.toggle")]
    assert '"ov-cap-reset"' in cap and "M3.viewer.reset()" in cap
    assert "reset: frame," in js
    assert "#page-overview .m3d-reset { display: none; }" in css


def test_info_page_facts_and_monitor():
    # The Info page carries the robot facts box (#ov-facts, keeping its id so the same render code
    # fills it) on top, then the live monitor block below. The standalone Monitor page is gone;
    # base attitude and parts are not here (they live on the home page).
    html = _read("index.html")
    info = html[html.index('id="page-info"'):]
    info = info[:info.index("</section>")]
    assert 'id="ov-facts"' in info
    assert 'data-i18n="ov.attitude"' not in info and 'id="ov-parts"' not in info
    for frag in ('id="mon-alerts"', 'class="grid-mon"', 'id="mon-link"', 'id="mon-health"',
                 'id="mon-safety"', 'id="mon-extra"'):
        assert frag in info, frag
    assert info.index('id="ov-facts"') < info.index('id="mon-alerts"')
    # No separate Monitor page remains.
    assert 'id="page-monitor"' not in html and 'data-page="monitor"' not in html


def _rule(css, selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, selector
    return m.group(1)


def test_overview_desktop_grid_fills_the_window():
    css = _read("app.css")
    desk = css[css.index("@media (min-width: 1101px) {"):]
    cols = _rule(desk, "#page-overview .grid-ov")
    # One column: the media region (stage + right-side column) fills the width.
    assert re.search(r"grid-template-columns:\s*minmax\(0, 1fr\)", cols)
    # Tall enough desktop windows: the page is bounded to the window and the stage becomes the
    # base layer filling the whole region. The info card (left), the camera rail (top right) and
    # the control dock (bottom right) float on top of it; the page has no title row.
    fit = css[css.index("@media (min-width: 1101px) and (min-height: 640px)"):]
    assert "height: 100%" in _rule(fit, "#page-overview.active")
    assert "position: absolute" in _rule(fit, "#page-overview .grid-ov")  # fills the region
    assert "overflow: hidden" in _rule(fit, ".ov-stagewrap")
    assert "position: absolute" in _rule(fit, ".ov-stage")  # base layer
    # .ov-side only groups the rail and the info card in the DOM; each floats on its own.
    assert "position: static" in _rule(fit, ".ov-side")
    info = _rule(fit, ".ov-info")
    assert "position: absolute" in info and "left: 16px" in info and "width: 340px" in info
    assert "top: 16px" in info and "top: 16px" in _rule(fit, ".ov-rail")
    # It holds the joints UI: bounded above the stage caption, scrolling inside.
    assert "max-height: calc(100% - 72px)" in info and "overflow-y: auto" in info
    # The stage caption is left-aligned under it (the card ends above it).
    assert "left: 16px" in _rule(fit, ".ov-stage-cap")
    rail = _rule(fit, ".ov-rail")
    assert "position: absolute" in rail and "right: 16px" in rail and "width: 180px" in rail
    assert "var(--dock-h)" in rail  # the rail ends above the dock
    dock = _rule(fit, ".ov-stagewrap > .ov-dock")
    assert "position: absolute" in dock and "right: 16px" in dock and "bottom: 16px" in dock
    # A camera on the stage fills from the info card's right edge (16 + 340px) to the window
    # edges, left-aligned so the picture always starts at the card's edge.
    cam = _rule(fit, ".ov-stage.cam .ov-tile img")
    assert "padding: 0 0 0 356px" in cam and "object-position: left center" in cam
    # Narrow screens: the stage goes full-width, the rail becomes a horizontal strip below it.
    narrow = css[css.index("@media (max-width: 1100px) {", css.index(".ov-stage {")):]
    assert "grid-column: 1 / -1" in _rule(narrow, ".ov-stagewrap")


def test_overview_stage_and_rail():
    # The media region is a Zoom-style stage + rail. The 3D tile (#ov-3d with a .m3d-host) and the
    # camera tiles are built in app.js so they can move between stage and rail; the stage fills the
    # region on desktop and the active source defaults to the 3D model.
    js = _read("app.js")
    assert 'ovActive: "3d"' in js
    assert 'id = "ov-3d"' in js and '"m3d-host"' in js
    assert '#ov-stage' in js and '#ov-rail' in js
    css = _read("app.css")
    # The stage and the dock share the media region's first grid cell (the dock sits at its
    # bottom-right); a short desktop window puts the side column in a 340px second column.
    assert "grid-area: 1 / 1" in _rule(css, ".ov-stagewrap > .ov-stage")
    assert "grid-area: 1 / 1" in _rule(css, ".ov-stagewrap > .ov-dock")
    desk = css[css.index("@media (min-width: 1101px) {"):]
    assert "340px" in _rule(desk, ".ov-stagewrap")


def test_overview_shows_an_rgbd_cameras_depth_after_its_colour():
    # An RGB-D camera gives the home page a second source, "depth:<name>", right after its colour
    # one, drawn by the depth stream; on the stage its caption carries the scale and readout.
    # The order comes from the panel registry (web/panels.js).
    js = _read("app.js")
    order = _read("panels.js")
    order = order[order.index("// A depth tile goes right after its colour one"):]
    assert "order.push(`depth:${k.slice(4)}`)" in order
    build = js[js.index("function buildOvTiles()"):js.index("function renderStage()")]
    assert "camView(c, true)" in build and 'ov.depth_of' in build
    stage = js[js.index("function renderStage()"):js.index("function relabelOvTiles()")]
    assert "depthBar(active.cam)" in stage
    css = _read("app.css")
    assert "nowrap" in _rule(css, ".ov-stage-cap:has(.depth-bar) b")


def test_rail_keeps_its_order_and_marks_the_source_on_the_stage():
    # 2026-12-20 user: clicking a thumbnail shows its source on the stage; no thumbnail moves.
    # Each source keeps one thumbnail in tile order, the one on the stage included (marked .on).
    js = _read("app.js")
    stage = js[js.index("function renderStage()"):js.index("function thumbShow(")]
    assert "if (key === active.key) continue;" not in stage
    assert "tile.th" in stage and "stageStandIn(tile)" in stage
    show = js[js.index("function thumbShow("):js.index("const THUMB_ICON")]
    assert 'classList.toggle("on", on)' in show and '"aria-pressed"' in show
    # A hiBench episode: the 3D world, the run's cameras, then the force view; none dropped.
    bench = js[js.index("function benchCamThumbs("):js.index("function benchRail(")]
    assert "for (const x of cams)" in bench and "filter(" not in bench
    assert bench.index("ov-bench-3d-thumb") < bench.index("ov-bench-cam-") < bench.index("ov-bench-thumb")
    force = js[js.index("function agentBenchForce("):js.index("document.addEventListener", js.index("function agentBenchForce("))]
    assert "benchRail(benchCamThumbs(c, ft))" in force and "smallT" not in force
    css = _read("app.css")
    assert "var(--accent)" in _rule(css, ".ov-thumb.on::after")


def test_featured_configs_show_no_depth():
    # 2026-12-20 user: the featured configs (and their motion controls) show colour only, by
    # default (2026-12-22: the panels menu can turn depth back on).
    js = _read("app.js")
    depth = js[js.index("function depthCams("):js.index("// Under a depth view")]
    assert 'if (panelHidden(s).has("depth")) return new Set();' in depth
    assert "const sessionUi = (s) => (s.ui &&" in js


def test_featured_configs_show_no_force_view():
    # 2026-12-21 user: no force / tactile source for the featured configs either (by default);
    # the force view takes its sensors from forceSensors, not the session directly.
    js = _read("app.js")
    assert 'panelHidden(s).has("force") ? [] : allForceSensors(s)' in js
    assert "fv.setSensors(S.session.name, forceSensors(S.session));" in js


def test_benchmarks_are_a_section_under_the_robots():
    # 2026-12-21 user: no Benchmark button next to All; a section of its own under the robot
    # cards, with its own search and filter, Featured = LIBERO, RoboDojo, LocoManiLab.
    html = _read("index.html")
    kinds = html[html.index('id="kind-filter"'):html.index('id="config-cards"')]
    assert 'data-kind="benchmark"' not in kinds
    sec = html[html.index('id="connect-bench"'):html.index("</section>", html.index('id="connect-bench"'))]
    assert html.index('id="config-cards"') < html.index('id="connect-bench"')
    for k in ("featured", "arm", "humanoid", "dog", ""):
        assert f'data-kind="{k}"' in sec
    assert 'id="bench-search"' in sec and 'id="bp-cards"' in sec
    # The Bench page's run summary is #bench-cards; ids stay unique.
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)), sorted({i for i in ids if ids.count(i) > 1})
    js = _read("app.js")
    # The Featured suites and their order come from the catalog (presets.yaml, test_presets).
    assert "(BP.info.featured || []).map(" in js and "BENCH_FEATURED" not in js
    assert '"hiui.bench.filter"' in js and 'if (kindFilter === "benchmark") kindFilter = "featured";' in js
    assert 'kindFilter === "benchmark"' not in js.replace('if (kindFilter === "benchmark")', "")


def test_picker_icons_are_emoji():
    # The robot dog is the dog emoji, the microduck a teddy bear (user 2026-12-21); no drawn SVGs.
    js = _read("app.js")
    # The duck's teddy bear is presets.yaml's robots.pollen-microduck.glyph (test_presets).
    assert 'dog: "🐕"' in js and "c.glyph || KIND_GLYPH[g]" in js
    assert "const glyph = configGlyph(c, g);" in js
    assert "GLYPH_SVG" not in js and "glyph-svg" not in _read("app.css")


def test_cameras_and_joints_have_no_nav_item():
    # Cameras are shown by the overview rail, and the Joints UI is reached from the home page's
    # base-attitude + parts panel, so neither has its own nav item for now. Both pages and their
    # routes stay in the DOM (hidden via CSS), so deep links and page parity still hold.
    css = _read("app.css")
    hide = _rule(css, '.sidenav a[data-page="cameras"], .sidenav a[data-page="joints"]')
    assert "display: none" in hide


def test_joints_live_in_the_home_info_card():
    # The whole joints UI is wrapped in #joints-body so it moves as one node (sliders + chart
    # survive). It sits in the home info card (#ov-jhost) while the home page shows; opening the
    # joints route gives it back to #page-joints. It is no longer a stage source.
    html = _read("index.html")
    assert 'id="joints-body"' in html
    js = _read("app.js")
    assert '$("#ov-jhost")' in js and '$("#page-joints")' in js
    for gone in ("showJointsOnStage", 'S.ovActive = "joints"', "norail", "renderOvBars", "ovGroup"):
        assert gone not in js, gone
    css = _read("app.css")
    assert ".ov-stage.joints" not in css and ".ov-tile-joints" not in css
    assert ".ov-bars" not in css and "button.part" not in css


def test_log_page_name():
    # The audit-log page is named "Log" (it shows event history), distinct from Monitor's live
    # "Safety and control" readings. The old "Safety" nav label is gone.
    js = _read("i18n.js")
    assert re.findall(r'"nav\.log":\s*"([^"]*)"', js) == ["日志", "Log"]
    assert '"nav.safety"' not in js


def _overview():
    html = _read("index.html")
    ov = html[html.index('id="page-overview"'):]
    return ov[:ov.index("</section>")]


def test_control_dock_holds_walk_pad_and_hold():
    # The walk pad and Hold moved from the page head into the control dock, which follows the
    # side column inside the media region (so it can float over the stage). The home page has no
    # title row (the robot's name is in the top bar); Reset went to the robot menu.
    ov = _overview()
    assert 'id="ov-title"' not in ov and 'class="page-head' not in ov.split('class="grid-ov', 1)[0]
    assert 'id="btn-reset"' not in _read("index.html")
    assert 'class="panel ov-dock"' in ov
    dock = ov[ov.index('id="ov-dock"'):]
    assert 'id="walk"' in dock and 'id="btn-hold"' in dock
    for k in "wsadqe":
        assert f'data-walk="{k}"' in dock, k
    assert 'id="walk-speed"' in dock and 'id="walk-v"' in dock
    assert ov.index('class="ov-side"') < ov.index('id="ov-dock"')


def test_reset_is_in_the_robot_menu():
    html = _read("index.html")
    menu = html[html.index('id="connect-menu"'):]
    menu = menu[:menu.index("</div>")]
    assert 'id="mi-reset"' in menu
    assert (menu.index('id="mi-switch"') < menu.index('id="mi-reset"')
            < menu.index('id="mi-disconnect"'))
    js = _read("app.js")
    assert '$("#mi-reset").addEventListener("click"' in js
    assert '$("#mi-reset").hidden = !s || s.mode === "view"' in js
    # On a phone the pill opens the same menu (no PHONE fall-through to the picker).
    assert "PHONE.matches" not in js


def test_sidenav_is_an_icon_rail():
    css = _read("app.css")
    assert "width: 72px" in _rule(css, ".sidenav")
    assert "display: none" in _rule(css, ".nav-group")
    phone = css[css.index("@media (max-width: 760px) {"):]
    # The phone tab bar: five tabs, a gap, then the e-stop's own cell. Agent and Bench take no
    # tab (user 2026-12-18: the phone layout waits, so the five tabs are Home, Info, Skills,
    # Motion, Log).
    assert "repeat(5, minmax(0, 1fr)) 10px var(--es-cell)" in _rule(phone, ".sidenav")
    assert "display: none" in _rule(
        phone, '.sidenav a[data-page="agent"], .sidenav a[data-page="bench"]')


def test_home_attitude_is_centred_and_hidden_for_a_fixed_base():
    # The horizon and its readout are one group centred in the card at every width (no
    # narrow-screen override back to flex-start). A fixed base hides the ball (it never tilts),
    # so only "Fixed base" shows, centred.
    css = _read("app.css")
    att = _rule(css, ".attitude")
    assert "justify-content: center" in att and "align-items: center" in att
    assert "justify-content: flex-start" not in css
    assert "display: none" in _rule(css, ".attitude.fixed #horizon")
    js = _read("app.js")
    assert '$(".ov-info .attitude").classList.toggle("fixed", !free)' in js
    # A new robot starts level: the previous one's tilt is cleared.
    on = js[js.index("function onSession()"):js.index("async function dropSession()")]
    assert '$("#horizon-g").removeAttribute("transform")' in on


def test_status_bar_robot_name_follows_the_session():
    # Disconnecting sends no more stream frames, so onSession sets #sb-conn itself.
    js = _read("app.js")
    on = js[js.index("function onSession()"):js.index("async function dropSession()")]
    assert '$("#sb-conn").textContent = "● " + topRobot(s)' in on
    top = js[js.index("function topRobot(s)"):js.index("function topRobotText()")]
    assert 't("top.not_connected")' in top


def test_top_bar_names_the_hibench_robot_during_an_episode():
    # No robot session, a hiBench episode driven here: the top bar names its robot.
    js = _read("app.js")
    top = js[js.index("function topRobot(s)"):js.index("function onSession()")]
    assert "AG.bench" in top and 't("top.bench_robot"' in top
    assert "topRobotText(); }" in js   # redrawn when the episode starts or ends


def test_hash_change_routes():
    # An edited address routes; go() writes the hash with replaceState, which fires no event.
    js = _read("app.js")
    assert 'window.addEventListener("hashchange"' in js
    h = js[js.index('window.addEventListener("hashchange"'):]
    h = h[:h.index("});")]
    # The overview counts as a different place with its agent panel (#agent) than without.
    assert "want === S.page" in h and "go(h)" in h
    assert "S.started = true" in js


def test_connect_search_matches_robot_and_kind():
    js = _read("app.js")
    m = js[js.index("function configMatches"):]
    m = m[:m.index("\n}")]
    # The kind as the picker groups it (``group``: "dog" for a quadruped), raw and as shown.
    for field in ("c.name", "c.robot", "c.group || c.kind", "kindLabel(g)"):
        assert field in m, field
    assert "replace(/[\\s_-]+/g, \" \")" in js  # space, _ and - are alike


def test_agent_controls_are_on_the_overview():
    # No agent page of its own: #agent is an alias of the overview, whose agent panel drives any
    # simulated robot or a hiBench episode (hiui.agent.bench). The overview opens with no robot
    # session while a hiBench episode is driven from hiUI.
    js, html = _read("app.js"), _read("index.html")
    assert 'id="page-agent"' not in html
    for id_ in ("ov-agent", "ov-agent-info", "ag-groups", "ag-stop", "ag-takeover", "ag-handback", "ag-end"):
        assert f'id="{id_}"' in html, id_
    assert 'const PAGE_ALIAS = { agent: "overview" }' in js
    line = js[js.index("const NO_ROBOT_PAGES"):]
    line = line[:line.index(";")]
    assert '"agent"' not in line and '"bench"' in line
    g = js[js.index("function go(page)"):]
    g = g[:g.index("\n}")]
    assert "PAGE_ALIAS[page]" in g and '(page === "overview" && AG.bench)' in g
    # #agent is the Agent nav item: it opens the panel; Home (#overview) closes it.
    assert 'if (asked === "agent") agPanelSet(true)' in g
    assert 'else if (asked === "overview") agPanelSet(false)' in g
    # Any simulated robot gets the panel, not only one connected for the agent.
    on = js[js.index("const agentOn = () =>"):]
    on = on[:on.index("};")]
    assert 's.mode === "sim"' in on and "agPanelOpen()" in on
    # The old full-screen agent layout is gone; the panel turns animation off while it shows.
    css = _read("app.css")
    assert "body.agent-mode" not in css and "#page-agent" not in css
    assert "body.agent-on, body.agent-on * { transition: none !important; animation: none !important; }" in css


def test_a_benchmark_start_disconnects_the_robot():
    # With a robot connected the pages show its sources, so the episode would never show
    # (2026-12-21 user): the robot is disconnected once the run has started; a real one asks.
    js = _read("app.js")
    start = js[js.index("async function startBenchEpisode()"):js.index("async function connectConfig(")]
    ask = start.index('robot.mode !== "sim" && !confirm(t("bp.confirm_disconnect"')
    post = start.index('"/api/bench/catalog/start"')
    drop = start.index("await dropSession()")
    assert ask < post < drop
    i18n = _read("i18n.js")
    assert i18n.count('"bp.confirm_disconnect"') == 2


def test_the_bench_wait_does_not_wait_on_the_launch_state():
    # GET /api/bench/launch can take 25 s on a fresh server (hibench's suites): the wait loop
    # checks the episode every second and reads the run's output on the side.
    js = _read("app.js")
    start = js[js.index("async function startBenchEpisode()"):js.index("async function connectConfig(")]
    loop = start[start.index("const wait = async () => {"):]
    assert "    readLaunch();" in loop and 'await api("/api/bench/launch")' not in loop


def test_the_bench_stage_camera_tile_comes_back_after_3d():
    # While the 3D world is on the stage, #ov-bench-tile is out of the document: looking it up
    # by id gave null, and the stage showed the text "null" after a camera thumbnail was clicked.
    js = _read("app.js")
    force = js[js.index("function agentBenchForce(c)"):js.index("function agentBenchForce(c)") + 900]
    assert "const tile = on3d ? bench3dTile() : AG.benchTile;" in force
    assert '$("#ov-bench-tile")' not in force
