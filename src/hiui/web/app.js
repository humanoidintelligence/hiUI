// hiUI front end: plain ES module, no build step.

const { createForceView } = window.HiForce;  // web/force.js

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
// Degrees with one decimal and a sign slot: U+2212 for minus, a figure space (U+2007, digit
// wide) otherwise, so the digits stay put as the value crosses zero.
const deg = (r) => {
  if (r == null || !Number.isFinite(r)) return "—";
  const a = (Math.abs(r) * 180 / Math.PI).toFixed(1);
  return (r < 0 && +a !== 0 ? "\u2212" : "\u2007") + a + "°";
};

const S = {
  configs: [], session: null, obs: null, status: null, events: [],
  selJoint: null, history: [], dragging: new Set(), page: "connect", user: null,
  lastMsg: null, stalled: false,  // performance.now() of the last WebSocket message
  ovActive: "3d", ovTiles: null,  // overview stage: key of the source on the stage; tile cache
};

// ------------------------------------------------------------------ API

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.method || "GET",
    headers: { "content-type": "application/json" },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  // Logged out (the session ran out, or an admin removed the account): back to the login page.
  if (r.status === 401 && !path.startsWith("/api/auth/")) showLogin();
  if (!r.ok) {
    // The server sends English `detail` plus a machine-readable `code` and `args` to translate.
    const err = new Error(data.detail || r.statusText);
    err.code = data.code; err.args = data.args || {}; err.status = r.status;
    throw err;
  }
  return data;
}

// ------------------------------------------------------------------ language and theme

const t = window.t, hasT = window.hasT;
// A server error in the current language, or the server's English text for unknown codes.
const errText = (e) => (e && e.code && hasT("err." + e.code) ? t("err." + e.code, e.args) : e.message);
// An alert in the current language; the kind is the part of the key before ":".
const alertText = (a) => {
  const k = "alert." + String(a.key || "").split(":")[0];
  return a.args && hasT(k) ? t(k, a.args) : a.text;
};
const kindLabel = (k) => (hasT("kind." + k) ? t("kind." + k) : k);
// The icon by group, unless the server's presets.yaml gives the robot its own (`glyph` in
// GET /api/configs: the microduck is a toy, a teddy bear, 2026-12-21 user).
const KIND_GLYPH = { humanoid: "🤖", arm: "🦾", dog: "🐕" };
const configGlyph = (c, g) => c.glyph || KIND_GLYPH[g] || "⚙️";
const SEP = () => t("common.sep");
// The picker's name for the session's config: a plugin config (hiWBC's g1_sonic) is built
// from its file, and `config` is that path; `config_name` is what the user picked.
const cfgName = (s) => s.config_name || s.config;

// Dates and times in the UI language, not the browser's.
const locale = () => (window.getLang() === "zh" ? "zh-CN" : "en");

// The language / theme buttons: one pair in the top bar, one on the login page.
const TOGGLES = [["#btn-lang", "#btn-theme"], ["#login-lang", "#login-theme"]];
function setToggle(b, text, title) {
  b.textContent = text; b.title = title; b.setAttribute("aria-label", title);
}
function renderToggles() {
  const dark = window.getTheme() === "dark", k = dark ? "theme.to_light" : "theme.to_dark";
  for (const [lang, theme] of TOGGLES) {
    setToggle($(lang), t("lang.toggle"), t("lang.title"));
    setToggle($(theme), dark ? "☀" : "☾", t(k));
  }
}
for (const [lang, theme] of TOGGLES) {
  $(lang).addEventListener("click", () => window.setLang(window.getLang() === "zh" ? "en" : "zh"));
  $(theme).addEventListener("click", () => window.setTheme(window.getTheme() === "dark" ? "light" : "dark"));
}

function toast(msg, err = false) {
  const el = document.createElement("div");
  el.className = "toast" + (err ? " err" : "");
  el.textContent = msg;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), err ? 6000 : 2500);
}

// A person's control while the agent holds the robot: take it over first (the agent's action
// ends taken_over), so the person's command never goes in under the agent's lease.
const PERSON_PATHS = ["/api/hold", "/api/align", "/api/targets", "/api/velocity",
  "/api/joint_velocity", "/api/gripper"];
async function personFirst(path) {
  const o = S.obs;
  if (!o || !o.agent_control) return;
  if (!(PERSON_PATHS.includes(path) || path.startsWith("/api/skills/"))) return;
  await api("/api/takeover", { method: "POST" });
  o.agent_control = false;
  toast(t("agent.toast_taken"));
}

async function act(path, body, okMsg) {
  try {
    await personFirst(path);
    const r = await api(path, { method: "POST", body: body || {} });
    if (okMsg) toast(okMsg);
    return r;
  } catch (e) { toast(errText(e), true); throw e; }
}

// ------------------------------------------------------------------ navigation

// Pages that work without a robot connected; the rest need a session. The overview also opens
// with no robot while a hiBench episode is driven from hiUI (hiui.agent.bench): its agent panel.
const NO_ROBOT_PAGES = ["connect", "users", "data", "bench"];
// The Agent nav item (#agent) is the overview with its agent panel open; Home closes the panel
// (a session connected for the agent, a hiBench episode and an agent account keep it).
const PAGE_ALIAS = { agent: "overview" };

function go(page) {
  const asked = page;
  if (asked === "agent") agPanelSet(true);
  else if (asked === "overview") agPanelSet(false);
  page = PAGE_ALIAS[page] || page;
  if (!S.session && !NO_ROBOT_PAGES.includes(page) && !(page === "overview" && AG.bench)) page = "connect";
  if (page === "users" && !(S.user && S.user.admin)) page = "connect";
  S.page = page;
  // The overview with its panel shows as #agent and lights the Agent item.
  const shown = page === "overview" && agPanelOn() ? "agent" : page;
  if (location.hash.slice(1) !== shown) history.replaceState(null, "", location.pathname + location.search + "#" + shown);
  $$("[data-page]").forEach((a) => a.classList.toggle("active", a.dataset.page === shown));
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === "page-" + page));
  if (page === "cameras") renderCams();
  if (page === "users") loadUsers();
  if (page === "overview") updateOverview();
  if (page === "info") renderMonitor();
  if (page === "motion") { renderMotion(); if (!motionP) loadMotion(); }
  if (page === "data") loadDatasets();
  if (page === "bench") startBenchPage(); else stopBenchPage();
  renderAgent(); agentSchedule();
  // The joints UI lives in the home page's info card; its own page (the route still works with
  // the nav item hidden) takes it back while it shows.
  if (page === "overview" || page === "joints") {
    const body = $("#joints-body");
    if (body) (page === "joints" ? $("#page-joints") : $("#ov-jhost")).append(body);
    updateJoints();
  }
  sync3d();
  queueCamViews();  // the views of the page now shown
}
$$("[data-page]").forEach((a) => a.addEventListener("click", () => {
  if (!a.classList.contains("disabled")) go(a.dataset.page);
}));
// An edited address or a #page link routes too. go() itself writes the hash with replaceState,
// which fires no hashchange, so this does not loop; S.page skips a hash already shown.
window.addEventListener("hashchange", () => {
  const h = location.hash.slice(1), want = PAGE_ALIAS[h] || h;
  const same = want === S.page && (want !== "overview" || (h === "agent") === agPanelOn());
  if (S.started && want && !same && $("#page-" + want)) go(h);
});

// ------------------------------------------------------------------ connect page

// "featured": one config per kind of robot (the server's `featured`); "arm" / "humanoid" / "dog":
// every config in that group (the server's `group`: hiRobot's kind, or "dog" for a quadruped); "": every config. A search looks through all of them.
// The old Benchmark tab ("benchmark") is a section of its own now: back to Featured.
let kindFilter = localStorage.getItem("hiui.configs.filter") ?? "featured";
if (kindFilter === "benchmark") kindFilter = "featured";
async function loadConfigs() {
  S.configs = await api("/api/configs");
  renderConfigs();
  renderBenchCards();   // here, not at load time: it needs helpers defined further down
}
// Search text: lower case, with space, "_" and "-" alike ("h1 inspire" finds unitree_h1_inspire).
const searchNorm = (x) => String(x || "").toLowerCase().replace(/[\s_-]+/g, " ").trim();
// A config matches when every word of the query is in its name, robot id ("unitree-g1") or kind
// (as shown, and the raw "humanoid" / "arm").
function configMatches(c, q) {
  if (!q) return true;
  const g = c.group || c.kind;
  const hay = searchNorm([c.name, c.robot, g, kindLabel(g)].join(" "));
  return q.split(" ").every((w) => hay.includes(w));
}
function renderConfigs() {
  const q = searchNorm($("#config-search").value);
  const box = $("#config-cards");
  box.innerHTML = "";
  const featured = kindFilter === "featured" && !q;
  for (const c of S.configs) {
    if (featured && !c.featured) continue;
    if (!configMatches(c, q)) continue;
    const g = c.group || c.kind;
    if (kindFilter && kindFilter !== "featured" && g !== kindFilter) continue;
    const card = document.createElement("div");
    card.className = "card";
    const glyph = configGlyph(c, g);
    card.innerHTML = `
      <div class="glyph">${glyph}</div>
      <div class="name">${c.name.replaceAll("_", "_<wbr>")}</div>
      ${c.featured && featured ? `<div class="cat">${t("cat." + c.featured)}</div>` : ""}
      <div class="meta">${c.error ? `<span class="tag bad">${t("connect.cant_load")}</span>` : `
        ${c.missing ? `<span class="tag bad" title="${esc(c.missing)}">${t("connect.no_model")}</span>` : ""}
        <span class="tag">${kindLabel(g)}</span>
        <span class="tag">${t("connect.n_joints", { n: c.dofs })}</span>
        ${c.cameras.length ? `<span class="tag">${t("connect.n_cameras", { n: c.cameras.length })}</span>` : ""}
        ${c.end_effectors.length ? `<span class="tag">${t("connect.n_ees", { n: c.end_effectors.length })}</span>` : ""}
        ${(c.layers || []).includes("wbc") ? `<span class="tag" title="${t("connect.wbc_title")}">${t("connect.wbc")}</span>` : ""}
        ${c.motion && c.motion.length ? `<span class="tag" title="${esc(c.motion.join(", "))}">${t("connect.motion_n", { n: c.motion.length })}</span>` : ""}
        ${c.sim ? `<span class="tag simtag">MuJoCo</span>` : ""}`}
      </div>`;
    if (!c.error) card.addEventListener("click", () => openConnect(c));
    else card.title = c.error;
    box.append(card);
  }
  if (!box.children.length) box.innerHTML = `<div class="empty">${t("connect.none")}</div>`;
}
$("#config-search").addEventListener("input", renderConfigs);
$$("#kind-filter button").forEach((b) => b.addEventListener("click", () => {
  $$("#kind-filter button").forEach((x) => x.classList.toggle("on", x === b));
  kindFilter = b.dataset.kind; localStorage.setItem("hiui.configs.filter", kindFilter);
  renderConfigs();
}));
$$("#kind-filter button").forEach((x) => x.classList.toggle("on", x.dataset.kind === kindFilter));

function openConnect(c, page = "overview") {
  const dlg = $("#dlg-connect");
  $("#dc-title").textContent = c.name;
  $("#dc-sub").textContent = t("dc.sub", { robot: c.robot, n: c.dofs }) + " · "
    + t(c.sim ? "dc.mujoco" : "dc.toy");
  $("#dc-sub").title = c.sim ? "" : t("sim.toy_why", { why: c.sim_why || "—" });
  const last = JSON.parse(localStorage.getItem("hiui.last." + c.name) || "{}");
  // A config with its own sim: section is a simulator only; others may also open the real
  // robot. "Sim" is MuJoCo when every body has an MJCF, else hiRobot's kinematic toy body.
  $$("#dc-modes input").forEach((i) => {
    i.checked = i.value === (c.sim_only ? "sim" : last.mode || "sim");
    i.closest("label").classList.toggle("disabled", c.sim_only && i.value !== "sim");
    i.disabled = c.sim_only && i.value !== "sim";
  });
  // Say why the real-robot options are greyed out, and which config opens the real one.
  const real = c.sim_only ? c.name.replace(/_mujoco(_.*)?$/, "") : "";
  $("#dc-note").textContent = !c.sim_only ? ""
    : S.configs.some((x) => x.name === real && !x.sim_only) ? t("dc.sim_only_real", { real })
      : t("dc.sim_only");
  // A *_mujoco preset whose model file is not installed: say how to put it in place, no Connect.
  $("#dc-missing").hidden = !c.missing;
  $("#dc-missing").textContent = c.missing ? t("dc.no_model", { why: c.missing }) : "";
  $("#dc-ok").disabled = !!c.missing;
  $("#dc-real input[name=nic]").value = last.nic || "";
  const sync = () => $("#dc-real").classList.toggle("show",
    $("#dc-modes input:checked").value !== "sim");
  $$("#dc-modes input").forEach((i) => (i.onchange = sync)); sync();
  dlg.onclose = async () => {
    if (dlg.returnValue !== "ok") return;
    const mode = $("#dc-modes input:checked").value;
    const nic = $("#dc-real input[name=nic]").value.trim();
    localStorage.setItem("hiui.last." + c.name, JSON.stringify({ mode, nic }));
    const overrides = mode !== "sim" && nic
      ? { body: { driver: { network_interface: nic } } } : {};
    // A featured robot that walks connects with its motion control (default_motion: the
    // G1 with SONIC, the duck with its policy) in sim; the Motion page turns it off.
    const name = mode === "sim" && c.default_motion ? c.default_motion : c.name;
    await connectConfig(name, mode, overrides, page);
  };
  dlg.showModal();
}
// ------------------------------------------------------------------ picker: Benchmark tab
// Page state for browser checks run by hand in headless Chrome: only with ?debug.
if (new URLSearchParams(location.search).has("debug")) {
  window.hiuiDebug = {
    get S() { return S; }, get BENCH() { return BENCH; }, get BP() { return BP; },
    startBenchEpisode: () => startBenchEpisode(),
    stubApi: (fn) => { const real = api; api = (p, o) => fn(p, o, real); },
  };
}
// One card per hiBench suite the tab supports (GET /api/bench/catalog: robot, simulator, task
// count, ready or why not). A ready card opens #dlg-bench: pick a task (its variant, and a trial
// when hibench can start any); Start runs one episode with the hiui_agent policy
// (POST /api/bench/catalog/start) and the overview opens with the agent panel on it.
const BP = { info: null, error: null, loading: null, suite: null, tasks: [], task: null };
function loadBenchCatalog(refresh = false) {
  if (BP.loading) return BP.loading;
  BP.loading = (async () => {
    try { BP.info = await api("/api/bench/catalog" + (refresh ? "?refresh=true" : "")); BP.error = null; }
    catch (e) { BP.error = e; BP.info = null; }
    BP.loading = null;
    renderBenchCards();
  })();
  return BP.loading;
}
const bpScene = (s) => t("bp.robot_in", { robot: (s.robot || {}).name || "—", sim: s.simulator || "—" });
// The benchmark section's Featured filter: the catalog's `featured`, in its order (presets.yaml;
// 2026-12-21 user); one hiBench does not give is left out. "arm" / "humanoid" / "dog": the
// suite's robot kind; "": every suite.
let benchFilter = localStorage.getItem("hiui.bench.filter") ?? "featured";
function benchSuites(q) {
  const all = BP.info.suites;
  if (benchFilter === "featured" && !q) {
    return (BP.info.featured || []).map((n) => all.find((s) => s.suite === n)).filter(Boolean);
  }
  return all.filter((s) => {
    const r = s.robot || {};
    if (benchFilter && benchFilter !== "featured" && r.kind !== benchFilter) return false;
    const hay = searchNorm([s.suite, s.title, r.name, r.kind, kindLabel(r.kind), s.simulator].join(" "));
    return !q || q.split(" ").every((w) => hay.includes(w));
  });
}
function renderBenchCards() {
  const box = $("#bp-cards");
  box.innerHTML = "";
  const empty = (k) => { box.innerHTML = `<div class="empty">${esc(k)}</div>`; };
  if (BP.error) return empty(BP.error.status === 404 ? t("bp.no_launcher") : errText(BP.error));
  if (!BP.info) { empty(t("bp.loading")); loadBenchCatalog(); return; }
  if (!BP.info.available) return empty(t("bp.no_hibench"));
  for (const s of benchSuites(searchNorm($("#bench-search").value))) {
    const r = s.robot || {};
    const card = document.createElement("div");
    card.className = "card bp-card" + (s.ready ? "" : " off");
    card.dataset.suite = s.suite;
    const glyph = KIND_GLYPH[r.kind] || "⚙️";
    const n = (k, v) => (v == null ? "" : `<span class="chip">${esc(t(k, { n: v }))}</span>`);
    card.innerHTML = `
      <div class="glyph">${glyph}</div>
      <div class="name">${esc(s.title || s.suite)}</div>
      <div class="bp-scene">${esc(bpScene(s))}</div>
      <div class="meta">
        <span class="chip ${s.ready ? "bp-ready" : "bp-not"}">${esc(t(s.ready ? "bp.ready" : "bp.not_ready"))}</span>
        ${r.kind ? `<span class="chip">${esc(kindLabel(r.kind))}</span>` : ""}
        ${n("connect.n_joints", r.dofs)}${n("bp.n_tasks", s.n_tasks)}
        ${(r.cameras || []).length ? n("connect.n_cameras", r.cameras.length) : ""}
        ${(r.end_effectors || []).length ? n("connect.n_ees", r.end_effectors.length) : ""}
      </div>
      ${s.ready ? "" : `<div class="bp-why">${esc(s.why || "")}</div>`}`;
    if (s.ready) card.addEventListener("click", () => openBench(s));
    else card.title = s.why || "";
    box.append(card);
  }
  if (!box.children.length) empty(t("bp.none"));
}
$("#bench-search").addEventListener("input", renderBenchCards);
$$("#bench-filter button").forEach((b) => b.addEventListener("click", () => {
  $$("#bench-filter button").forEach((x) => x.classList.toggle("on", x === b));
  benchFilter = b.dataset.kind; localStorage.setItem("hiui.bench.filter", benchFilter);
  renderBenchCards();
}));
$$("#bench-filter button").forEach((x) => x.classList.toggle("on", x.dataset.kind === benchFilter));
async function openBench(s) {
  const dlg = $("#dlg-bench"), v = s.variants;
  BP.suite = s; BP.task = null;
  $("#bp-title").textContent = s.title || s.suite;
  $("#bp-sub").textContent = bpScene(s);
  $("#bp-variant-l").hidden = !v;
  if (v) {
    // Each variant with what the agent panel cannot do with its robot (LocoManiLab's SONIC and
    // HEFT take motion latents only); the dialog starts on v.pick, one the panel can drive.
    $("#bp-variant-name").textContent = t("bp.variant", { option: v.option });
    $("#bp-variant").innerHTML = v.values.map((x) => {
      const note = ((v.info || {})[x] || {}).panel_note;
      return `<option value="${esc(x)}"${x === (v.pick || v.default) ? " selected" : ""}${note ? ` title="${esc(t(note))}"` : ""}>${esc(x)}${note ? ` — ${esc(t("bp.no_buttons"))}` : ""}</option>`;
    }).join("");
  }
  $("#bp-search").value = "";
  $("#bp-trial").value = 0;
  $("#bp-trial").disabled = !s.trial_pick;
  $("#bp-note").textContent = s.trial_pick ? "" : t("bp.trial0");
  $("#bp-why").hidden = true;
  $("#bp-ok").disabled = true;
  dlg.onclose = () => { if (dlg.returnValue === "ok") startBenchEpisode(); };
  if (!dlg.open) dlg.showModal();
  await loadBenchTasks();
}
// The variant chosen, its query string ("" for the default) and the agent panel's note on it.
function bpVariant() {
  const v = BP.suite.variants;
  if (!v) return { name: "", q: "", note: BP.suite.panel_note || "" };
  const name = $("#bp-variant").value;
  const info = (v.info || {})[name];
  return { name, q: name !== v.default ? `?variant=${encodeURIComponent(name)}` : "",
           note: info ? info.panel_note : name === v.default ? BP.suite.panel_note || "" : "" };
}
function bpShowState(d) {
  const ok = !!d.ready;
  $("#bp-why").hidden = ok;
  $("#bp-why").textContent = ok ? "" : d.why || t("bp.not_ready");
  const note = d.panel_note != null ? d.panel_note : bpVariant().note;
  $("#bp-panel-note").hidden = !note;
  $("#bp-panel-note").textContent = note ? t(note) : "";
  BP.ready = ok;
  bpCheckTrial();
}
// A variant that changes the tasks (LIBERO's suite) reloads them; one that only changes the
// robot (LocoManiLab's wbc, changes_tasks false) keeps the list and the task picked.
async function onBenchVariant() {
  if (!BP.suite) return;
  const v = BP.suite.variants;
  if (!v || v.changes_tasks !== false) return loadBenchTasks();
  try { bpShowState(await api(`/api/bench/catalog/${encodeURIComponent(BP.suite.suite)}${bpVariant().q}`)); }
  catch (e) { toast(errText(e), true); }
}
async function loadBenchTasks() {
  const s = BP.suite, box = $("#bp-tasks");
  box.innerHTML = `<div class="bp-empty">${esc(t("bp.loading"))}</div>`;
  BP.tasks = []; BP.task = null; $("#bp-ok").disabled = true;
  try {
    const d = await api(`/api/bench/catalog/${encodeURIComponent(s.suite)}${bpVariant().q}`);
    BP.tasks = d.tasks || [];
    bpShowState(d);
  } catch (e) { box.innerHTML = `<div class="bp-empty">${esc(errText(e))}</div>`; return; }
  renderBenchTasks();
}
function renderBenchTasks() {
  const box = $("#bp-tasks"), q = searchNorm($("#bp-search").value);
  const rows = BP.tasks.filter((tk) => !q || q.split(" ").every((w) =>
    searchNorm([tk.id, tk.name, tk.instruction].join(" ")).includes(w)));
  // hiBench's assets false: greyed out, not pickable (RoboDojo has 1 of its 54 here).
  box.innerHTML = rows.length ? rows.map((tk) => `<div class="bp-task${tk.id === BP.task ? " on" : ""}${tk.assets === false ? " no-assets" : ""}" role="option" aria-selected="${tk.id === BP.task}" aria-disabled="${tk.assets === false}"${tk.assets === false ? ` title="${esc(t("bp.no_assets"))}"` : ""} data-id="${tk.id}">
      <span class="id">${tk.id}</span><span class="ins">${esc(tk.instruction || tk.name || "")}</span>
      <span class="tr">${tk.trials == null ? "" : esc(t("bp.n_trials", { n: tk.trials }))}</span>
      <span class="nm">${esc(tk.name || "")}</span></div>`).join("")
    : `<div class="bp-empty">${esc(t(BP.tasks.length ? "bp.no_match" : "bp.no_tasks"))}</div>`;
}
$("#bp-tasks").addEventListener("click", (e) => {
  const row = e.target.closest(".bp-task");
  if (!row || row.classList.contains("no-assets")) return;
  BP.task = Number(row.dataset.id);
  $$("#bp-tasks .bp-task").forEach((x) => {
    x.classList.toggle("on", x === row);
    x.setAttribute("aria-selected", String(x === row));
  });
  bpCheckTrial();
});
// Trials go 0 .. the picked task's own trials - 1 (RoboDojo has tasks of 25 and of 50).
function bpCheckTrial() {
  const tk = BP.tasks.find((x) => x.id === BP.task);
  const n = tk && tk.trials != null ? tk.trials : null;
  $("#bp-trial").max = n != null ? n - 1 : "";
  const tr = Number($("#bp-trial").value);
  const bad = !Number.isInteger(tr) || tr < 0 || (n != null && tr >= n);
  // A disabled Start button always says why (a ready suite: no task picked, or a bad trial).
  const missing = BP.tasks.filter((x) => x.assets === false).length;
  $("#bp-note").textContent = BP.ready && BP.task == null
    ? t("bp.pick_task") + (missing ? ` · ${t("bp.n_no_assets", { n: missing })}` : "")
    : !BP.suite.trial_pick ? t("bp.trial0")
      : bad && n != null ? t("bp.trial_range", { max: n - 1 }) : "";
  $("#bp-ok").disabled = !BP.ready || BP.task == null || bad;
}
$("#bp-trial").addEventListener("input", bpCheckTrial);
$("#bp-tasks").addEventListener("dblclick", (e) => {
  if (e.target.closest(".bp-task") && !$("#bp-ok").disabled) $("#dlg-bench").close("ok");
});
$("#bp-search").addEventListener("input", renderBenchTasks);
$("#bp-variant").addEventListener("change", onBenchVariant);
// Start the episode, then the overview with the agent panel once the episode reaches it.
// A connected robot is disconnected once the run has started (a real one asks first): the pages
// show a robot's own sources while it is connected, so the episode would never show
// (2026-12-21 user).
// The run started here, if one is still going: asks to end it, stops it and waits until it has
// exited (the stop sends SIGTERM after STOP_S, 10 s, SIGKILL after as long again). False: keep it.
async function endBenchRun(next) {
  let st;
  try { st = await api("/api/bench/launch"); } catch (e) { toast(errText(e), true); return false; }
  const run = st && st.run;
  if (!run || run.state === "ended") return true;
  const title = (id) => { const x = ((BP.info || {}).suites || []).find((q) => q.suite === id);
    return (x && x.title) || id; };
  if (!confirm(t("bp.confirm_replace", { old: title(run.suite), suite: next.title || next.suite }))) return false;
  toast(t("bp.ending", { old: title(run.suite) }));
  try { await api("/api/bench/launch/stop", { method: "POST" }); }
  catch (e) { if (e.code !== "bench_not_running") { toast(errText(e), true); return false; } }
  for (const end = Date.now() + 40000; Date.now() < end;) {
    await new Promise((r) => setTimeout(r, 500));
    const cur = await api("/api/bench/launch").catch(() => null);
    if (cur) noteLaunch(cur);
    if (cur && (!cur.run || cur.run.state === "ended")) return true;
  }
  toast(t("bp.end_timeout", { old: title(run.suite) }), true);
  return false;
}
async function startBenchEpisode() {
  const s = BP.suite, body = { suite: s.suite, task: BP.task, trial: Number($("#bp-trial").value) || 0 };
  const vn = bpVariant().name;
  if (s.variants && vn !== s.variants.default) body.variant = vn;
  // Asked of the server, not S.session: the page may not have read it yet, or another tab connected one.
  let robot = null;
  try { const cur = await api("/api/session"); robot = cur.connected ? cur : null; }
  catch (e) { toast(errText(e), true); return; }
  if (robot && robot.mode !== "sim" && !confirm(t("bp.confirm_disconnect", { robot: robot.name }))) return;
  // One run at a time (bench_busy): a run started here that is still going is ended first, once
  // the person says so; "Switch config" leaves it going (2026-12-22 user).
  if (!(await endBenchRun(s))) return;
  try {
    await api("/api/bench/catalog/start", { method: "POST", body });
  } catch (e) { toast(errText(e), true); return; }
  if (robot) {
    try { await dropSession(); } catch (e) { toast(errText(e), true); }
  }
  agPanelSet(true);
  // The run needs a few seconds (LIBERO about 5 s, some simulators tens of seconds) before its
  // episode reaches the agent panel:
  // a dialog says so, with the time gone, the run's last output lines and a way to cancel.
  const dlg = $("#dlg-bench-wait"), t0 = Date.now(), end = t0 + 180000;
  const label = t("bp.started", { suite: s.title || s.suite, task: BP.task });
  // done: stop polling (cancelled, ended, or gone to the run output). "Wait in the background"
  // only closes the dialog: polling goes on and the Agent page still opens with the episode.
  let done = false;
  const closeLabel = (key) => { const b = $("#bw-close"); b.dataset.i18n = key; b.textContent = t(key); };
  $("#bw-title").textContent = label;
  $("#bw-log").textContent = ""; $("#bw-err").hidden = true;
  $("#bw-stop").hidden = false; closeLabel("bw.hide");
  const fail = (msg, ended) => {
    $("#bw-err").textContent = msg; $("#bw-err").hidden = false;
    // A run that has not ended (slow to start) can still be cancelled from here.
    if (ended) { done = true; $("#bw-stop").hidden = true; closeLabel("bw.close"); }
    if (!dlg.open) dlg.showModal();
  };
  dlg.onclose = async () => {
    const v = dlg.returnValue;
    if (v === "stop") {
      done = true;
      try { await api("/api/bench/launch/stop", { method: "POST" }); toast(t("bw.stopped")); }
      catch (e) { toast(errText(e), true); }
    } else if (v === "bench") { done = true; go("bench"); }
  };
  dlg.returnValue = "";
  if (!dlg.open) dlg.showModal();
  let timedOut = false, launchOut = false;
  // The run's output and state, read on the side: on a fresh server GET /api/bench/launch first
  // asks hibench for its suites (25 s once, measured 2026-12-21), and the episode must not wait.
  const readLaunch = async () => {
    if (launchOut) return;
    launchOut = true;
    const st = await api("/api/bench/launch").catch(() => null);
    launchOut = false;
    if (done || !st) return;
    noteLaunch(st);
    const run = st.run, log = st.log || [];
    $("#bw-log").textContent = log.slice(-4).join("\n");
    // A run that ended before its episode came up (the simulator failed): say so, with its output.
    if (run && run.state === "ended") fail(t("bp.run_ended", { log: log.slice(-1)[0] || "" }), true);
  };
  const wait = async () => {
    if (done) return;
    await pollAgent();
    if (done) return;   // cancelled or sent to the run output while that request was out
    if (AG.bench) { done = true; if (dlg.open) dlg.close("ok"); go("agent"); return; }
    readLaunch();
    const secs = Math.round((Date.now() - t0) / 1000);
    $("#bw-state").textContent = t("bw.waiting", { s: secs });
    if (!timedOut && Date.now() >= end) { timedOut = true; fail(t("bp.no_episode"), false); }
    setTimeout(wait, timedOut ? 3000 : 1000);
  };
  wait();
}

async function connectConfig(name, mode, overrides, page = "overview") {
  toast(t("toast.connecting", { name }));
  try {
    S.session = await api("/api/session", { method: "POST", body: { config: name, mode, overrides } });
    onSession(); go(page);
  } catch (e) { toast(errText(e), true); if (S.page === "motion") renderMotion(); }
}

// ------------------------------------------------------------------ confirm dialog

function confirmReal(title, body) {
  if (!S.session || S.session.mode === "sim") return Promise.resolve(true);
  return new Promise((res) => {
    const dlg = $("#dlg-confirm");
    $("#cf-title").textContent = title; $("#cf-body").textContent = body;
    $("#cf-check").checked = false; $("#cf-ok").disabled = true;
    $("#cf-check").onchange = () => ($("#cf-ok").disabled = !$("#cf-check").checked);
    dlg.onclose = () => res(dlg.returnValue === "ok");
    dlg.showModal();
  });
}

// ------------------------------------------------------------------ session chrome

// The robot the top bar and the status bar name: the session's, or a hiBench episode's.
function topRobot(s) {
  if (s) return cfgName(s);
  return AG.bench ? t("top.bench_robot", { robot: (AG.state && AG.state.robot) || "hibench" })
    : t("top.not_connected");
}
function topRobotText() {
  const s = S.session;
  $("#robot-name").textContent = topRobot(s);
  $("#robot-pill").classList.toggle("live", !!s || AG.bench);
  $("#sb-conn").textContent = "● " + topRobot(s);
}

function onSession() {
  const s = S.session;
  if (RV) RV.reset();  // the readings view: another robot's numbers
  // Another robot (or none): the last frames are not its pictures.
  CAMS.url.forEach((u) => URL.revokeObjectURL(u)); CAMS.url.clear();
  queueCamViews();
  document.body.classList.toggle("has-session", !!s);
  $$(".sidenav a.needs-session").forEach((a) => a.classList.toggle("disabled", !s));
  agentNav();
  $("#robot-pill").classList.toggle("live", !!s || AG.bench);
  $("#robot-name").textContent = topRobot(s);
  const tag = $("#mode-tag");
  tag.className = "mode-tag" + (s ? " " + s.mode : "");
  // The backend part is its own span so a phone can drop it and keep room for the name.
  tag.textContent = s ? t("mode." + s.mode) : "";
  if (s && s.sim_backend) {
    const be = document.createElement("span");
    be.className = "mode-be";
    be.textContent = " · " + t("sim." + s.sim_backend);
    tag.append(be);
  }
  tag.title = s && s.sim_backend === "toy" ? t("sim.toy_why", { why: s.sim_error || "—" }) : "";
  $("#topbar").className = "topbar" + (s ? " mode-" + s.mode : "");
  $("#btn-claim").classList.toggle("show", !!s && s.mode !== "view");
  // Reset needs control, which a read-only connection never gets.
  $("#mi-reset").hidden = !s || s.mode === "view";
  // Phone: the connect page shows the current robot with a disconnect button.
  $("#connect-current").innerHTML = s
    ? `<span class="mode-tag ${s.mode}">${tag.textContent}</span><b title="${esc(s.config)}">${esc(cfgName(s))}</b>
       <button class="btn small" id="btn-disconnect2">${t("connect.disconnect_short")}</button>` : "";
  if (s) $("#btn-disconnect2").addEventListener("click", disconnect);
  S.history = []; S.selJoint = null;
  $("#horizon-g").removeAttribute("transform");
  // The status bar's robot name otherwise waits for the next stream frame (none after a disconnect).
  $("#sb-conn").textContent = "● " + topRobot(s);
  resetModel3d();
  if (s) { renderOverview(); buildJoints(); renderSkills(); }
  S.motion = null; motionNav(); loadMotion();
  agentNav(); renderAgent();
}

async function dropSession() {
  await api("/api/session", { method: "DELETE" });
  S.session = null; S.obs = null; onSession();
}
async function disconnect() { await dropSession(); go("connect"); }
// Robot pill: no robot -> the picker; with a robot -> a menu (switch robot / reset /
// disconnect), on a phone as well as on a desktop.
const closeMenu = () => $("#connect-wrap").classList.remove("open");
$("#robot-pill").addEventListener("click", (e) => {
  e.stopPropagation();
  if (!S.session) { go("connect"); return; }
  $("#connect-wrap").classList.toggle("open");
});
$("#mi-switch").addEventListener("click", () => { closeMenu(); go("connect"); });
$("#mi-disconnect").addEventListener("click", async () => {
  closeMenu();
  if (S.session.mode !== "sim" && !confirm(t("connect.confirm_disconnect"))) return;
  await disconnect();
});
document.addEventListener("click", (e) => { if (!e.target.closest("#connect-wrap")) closeMenu(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); });
// Fold the joint chart (used on a phone, where it sits above the list).
$("#chart-head").addEventListener("click", () => $(".chart-panel").classList.toggle("folded"));

$("#btn-claim").addEventListener("click", async () => {
  if (S.obs && S.obs.agent_control) { await act("/api/takeover", {}, t("agent.toast_taken")); return; }
  if (S.obs && S.obs.control) { await act("/api/release", {}, t("toast.released")); return; }
  if (!(await confirmReal(t("cf.claim_title"), t("cf.claim_body")))) return;
  await act("/api/claim", {}, t("toast.claimed"));
});

async function estop() {
  try { await api("/api/estop", { method: "POST" }); } catch (e) { toast(errText(e), true); }
}
$("#btn-estop").addEventListener("click", estop);
document.addEventListener("keydown", (e) => {
  if (e.code === "Space" && !["INPUT", "TEXTAREA"].includes(document.activeElement.tagName)
      && S.session) { e.preventDefault(); estop(); }
});
const doReset = async () => {
  if (!(await confirmReal(t("ov.reset"), t("cf.reset_body")))) return;
  await act("/api/reset", {}, t("toast.reset"));
};
$("#mi-reset").addEventListener("click", () => { closeMenu(); doReset(); });
// Reconnect the same config with an end effector IK layer (agent: true; sim only). In the
// agent panel's person card, for a robot with no end effector buttons.
$("#ag-reconnect-ik").addEventListener("click", async () => {
  const name = cfgName(S.session);
  toast(t("toast.connecting", { name }));
  try {
    S.session = await api("/api/session", { method: "POST", body: { config: name, mode: "sim", agent: true } });
    onSession(); go("agent");
  } catch (e) { toast(errText(e), true); }
});

// ------------------------------------------------------------------ agent panel (overview)
// The agent controls live on the overview page, in a panel on its right (#ov-agent) and a
// status strip under the stage (#ov-agent-info). They show while an agent drives something:
// this page's robot in an agent sim session (session.agent), or a hiBench episode started
// from the Bench page (GET /api/agent/state answers source "bench"; no robot session needed).
// Made for a computer-use model reading screenshots as much as for a person: a fixed place
// and width, big labelled buttons, every number as text, no motion (body.agent-on).
// Polls /api/agent/state: every AGENT_POLL_MS while the panel shows on the overview, every
// AGENT_IDLE_MS otherwise (so a hiBench episode is noticed with no robot connected).

const AGENT_POLL_MS = 500, AGENT_IDLE_MS = 2000;
// How long the error of an agent click stays in the banner (ms).
const AGENT_ERR_MS = 8000;
const AG = { timer: null, state: null, busy: false, live: null, bench: false, err: null,
  page: 0, sub: 0, pages: [], cam: "" };
// A number for a screenshot: signed, fixed decimals ("+0.412", "-12").
const agNum = (v, d) => (v == null || !isFinite(v) ? "—" : (v < 0 ? "-" : "+") + Math.abs(+v).toFixed(d));

// Label of an action: "#3 move".
const agWhat = (a) => (hasT("agent.kind." + a.kind) ? t("agent.kind." + a.kind) : a.kind);
const agText = (x) => (x && x.key && hasT(x.key) ? t(x.key, x.args || {}) : "");
const agArgs = (a) => esc(JSON.stringify(a.args));
const agUser = () => !!(S.user && S.user.role === "agent");
// The panel shows on a hiBench episode (going, or ended with no robot), or on any simulated
// robot when it is opened: the Agent nav item (#agent) opens it, Home (#overview) closes it.
// A session connected for the agent and an agent account always have it. Kept per tab.
const agPanelKey = "hiui.agentPanel";
const agPanelOpen = () => sessionStorage.getItem(agPanelKey) === "1";
const agPanelSet = (on) => (on ? sessionStorage.setItem(agPanelKey, "1") : sessionStorage.removeItem(agPanelKey));
const agentOn = () => {
  const st = AG.state;
  if (!st || st.error) return false;
  if (st.source === "bench") return !!st.bench;
  const s = S.session;
  return !!s && s.mode === "sim" && (!!s.agent || agUser() || agPanelOpen());
};
// Whether the overview shows as the Agent item (#agent); also before the first state poll.
const agPanelOn = () => AG.bench || agUser() || agPanelOpen() || !!(S.session && S.session.agent);
// The Agent nav item works with a simulated robot or a hiBench episode.
const agentCan = () => AG.bench || (!!S.session && S.session.mode === "sim");

function agentSchedule() {
  clearTimeout(AG.timer);
  const fast = S.page === "overview" && agentOn();
  AG.timer = setTimeout(pollAgent, fast ? AGENT_POLL_MS : AGENT_IDLE_MS);
}
async function pollAgent() {
  // A page with no robot and no hiBench run gets 409 here: nothing drives an agent.
  try { AG.state = await api("/api/agent/state"); }
  catch (e) {
    if (e.status === 401) return;  // logged out: the login page is up; enter() starts this again
    AG.state = e.status === 409 ? null : { error: errText(e) };
  }
  const bench = !!(AG.state && AG.state.source === "bench");
  if (bench !== AG.bench) { AG.bench = bench; agentNav(); topRobotText(); }
  // The overview with no robot is only for a hiBench episode; once it is gone, back to the picker.
  if (S.page === "overview" && !S.session && !AG.bench && !(AG.state && AG.state.error)) go("connect");
  renderAgent();
  agentSchedule();
}
// The Overview nav item is usable with no robot while a hiBench episode is driven from here.
// A run started from here is going (last /api/bench/launch read).
let benchRunGoing = false;
function noteLaunch(st) {
  const run = st && st.run;
  benchRunGoing = !!run && run.state !== "ended";
}
function agentNav() {
  const a = $('.sidenav a[data-page="overview"]');
  if (a) a.classList.toggle("disabled", !S.session && !AG.bench);
  // Bench has no side bar item for now (user 2026-12-21: the page is still rough); episodes
  // start from the connect page's benchmark section. Its route (#bench) and the launch
  // dialog's "Run output" button still open it.
  const b = $('.sidenav a[data-page="bench"]');
  if (b) b.hidden = true;
  const ag = $('.sidenav a[data-page="agent"]');
  if (ag) {
    ag.classList.toggle("disabled", !agentCan());
    ag.title = agentCan() ? "" : t("nav.agent_off");
  }
}

function renderAgent() {
  const on = agentOn(), st = AG.state;
  document.body.classList.toggle("agent-on", on && S.page === "overview");
  $("#page-overview").classList.toggle("agent-on", on);
  $("#page-overview").classList.toggle("no-robot", !S.session);
  $("#ov-agent").hidden = !on; $("#ov-agent-info").hidden = !on;
  if (!S.session && S.page === "overview") agentStage();
  if (!on) return;
  if (st.error) { $("#ag-banner").textContent = st.error; $("#ag-banner").className = "ag-banner show bad"; return; }
  const bench = st.source === "bench" ? st.bench : null;
  if (bench && S.page === "overview") agentBenchCamera();
  $("#ag-holder").textContent = st.agent_control ? t("agent.holder_agent")
    : bench ? t("agent.holder_person_bench") : st.holder ? t("agent.holder_person", { name: st.holder }) : t("agent.holder_none");
  $("#ag-holder").title = $("#ag-holder").textContent;
  // Status: label / value rows, text only, the same rows for a robot whatever happens (e-stop
  // and fault always have a row: "No", "none"). Numbers are signed and fixed-width, in the units
  // and frames of MCP agent_observe (base: odom, end effector: base frame, metres). Text from
  // the robot or the benchmark is marked (ext): a dashed box, data rather than instructions.
  const rows = [];
  if (bench) {
    const ep = bench.episode;
    rows.push([t("agent.bench_run"), bench.going ? bench.run : t("agent.bench_run_ended", { run: bench.run }), true]);
    if (ep) {
      rows.push([t("agent.bench_episode"), t("agent.bench_episode_val", { task: ep.task_id, trial: ep.trial, n: bench.episodes })]);
      rows.push([t("agent.bench_task"), ep.instruction || "", true, true]);
      const live = AG.live && AG.live.state;
      // The step budget is the hibench track's: the agent track's (several times a VLA's)
      // when hibench has tracks, else the standard (VLA) one.
      if (ep.max_steps != null) rows.push([t(bench.track === "agent" ? "agent.bench_steps_agent" : "agent.bench_steps_standard"), t("agent.bench_steps_val", { n: live && live.step != null ? live.step : "?", max: ep.max_steps })]);
      rows.push([t("agent.bench_state"), t("agent.bench_st." + ep.state) + (ep.reason ? ` (${ep.reason})` : "")]);
    }
  } else rows.push([t("agent.robot"), st.robot, true]);
  rows.push([t("estop.label"), st.estopped ? t("agent.yes") : t("agent.no")]);
  rows.push([t("agent.fault"), st.fault || t("agent.none"), !!st.fault]);
  if (st.battery != null) rows.push([t("agent.battery"), Math.round(st.battery * 100) + "%"]);
  if (st.max_joint_temperature != null) rows.push([t("agent.temp"), Math.round(st.max_joint_temperature) + " °C"]);
  if (st.base) rows.push([t("agent.base"), t("agent.base_val", { x: agNum(st.base.x, 2), y: agNum(st.base.y, 2), yaw: agNum(st.base.yaw_deg, 0) }), false, true]);
  for (const [ee, p] of Object.entries(st.ee || {})) {
    if (p) rows.push([t("agent.ee", { ee }), t("agent.ee_val", { x: agNum(p[0], 3), y: agNum(p[1], 3), z: agNum(p[2], 3) }), false, true]);
  }
  for (const [ee, g] of Object.entries(st.gripper || {})) rows.push([t("agent.grip", { ee }), Number(g).toFixed(2)]);
  if (st.ik_note) rows.push([t("agent.ik_label"), st.ik_note, true, true]);
  if (bench && st.bench_note) rows.push([t("agent.bench_note_label"), t(st.bench_note)]);
  // Short rows two a line; a long one (a position, the task) a line of its own.
  $("#ag-status").innerHTML = rows.map(([k, v, ext, wide]) =>
    `<div class="ag-row${wide ? " wide" : ""}"><dt>${esc(k)}</dt><dd${ext ? ' class="ag-ext"' : ""} title="${esc(v)}">${esc(v)}</dd></div>`).join("");
  // Last action (or the one running).
  const a = st.running || st.last;
  $("#ag-last").innerHTML = !a ? `<span class="muted">${t("agent.none_yet")}</span>`
    : st.running ? `<b>${esc(t("agent.running", { id: a.id, what: agWhat(a), s: a.elapsed }))}</b><div class="ag-args">${agArgs(a)}</div>`
      : `<b class="ag-st-${esc(a.status)}">#${a.id} ${esc(agWhat(a))}: ${esc(t("agent.st." + a.status))}</b>
         <div>${esc(agText(a.result))} ${a.clipped ? esc(t("agent.clipped")) : ""}</div>
         <div class="ag-args">${agArgs(a)}</div>
         ${a.detail ? `<div class="ag-robot-says">${esc(t("agent.from_robot"))} <span class="ag-ext">${esc(a.detail)}</span></div>` : ""}`;
  // Banner: why the buttons are off.
  const banner = $("#ag-banner");
  const why = bench ? (st.estopped ? t("agent.estopped") : st.blocked ? (st.blocked_text ? agText(st.blocked_text) : t("agent.bench_blocked", { why: st.blocked }))
    : st.running ? t("agent.waiting", { id: st.running.id }) : "")
    : !st.allowed ? t("agent.not_allowed", { why: agText(st.why_text) || st.why })
      : st.estopped ? t("agent.estopped")
        : !st.agent_control ? t("agent.not_holder")
          : st.running ? t("agent.waiting", { id: st.running.id }) : "";
  // Always one box in the same place: why the buttons are off, the error of the last click (a
  // toast would cover the buttons), or "ready".
  const err = AG.err && Date.now() - AG.err.at < AGENT_ERR_MS ? AG.err.text : "";
  banner.textContent = err || why || t("agent.ready");
  banner.className = "ag-banner show" + (err || (why && !(st.running && st.agent_control)) ? " bad" : why ? "" : " ok");
  if (!bench && !st.allowed && !a) $("#ag-last").innerHTML = `<b class="ag-st-refused">${esc(t("agent.not_allowed_short"))}</b>`
    + `<div class="ag-ext">${esc(agText(st.why_text) || st.why)}</div>`;
  // Buttons: tabs, pages, then the fixed row (agBuild). Built only when the groups, the
  // language or the room change, so a click is never lost and nothing moves under the pointer.
  const groups = st.groups || [];
  agBuild(groups);
  agJointValues(st);
  agFirstCamera();
  agEnable();
  $("#ag-stop").disabled = !st.running;
  // A person's buttons; an agent account never sees them.
  const going = !bench || bench.going;
  $("#ag-person").hidden = agUser();
  $("#ag-takeover").disabled = !going || !st.agent_control;
  $("#ag-handback").disabled = !going || st.agent_control || st.estopped || (!bench && !st.allowed);
  // Why it is off when agent mode refuses this robot (it falls with no balance controller).
  $("#ag-handback-why").hidden = !!bench || st.allowed;
  $("#ag-handback-why").textContent = !bench && !st.allowed ? agText(st.why_text) || st.why : "";
  $("#ag-end").hidden = !bench;
  $("#ag-reset").hidden = !!bench || !st.estopped;
  $("#ag-end").disabled = !(bench && bench.going && bench.episode && bench.episode.state === "open");
  // No end effector buttons on a robot that reports end effectors: offer to reconnect it with
  // an IK layer, unless it was connected so already (ik_note then says why it has none).
  const s = S.session, hasArm = groups.some((g) => g.id.startsWith("arm:"));
  const ikOffer = !bench && !!s && s.mode === "sim" && !s.agent && !hasArm && (s.end_effectors || []).length > 0;
  $("#ag-reconnect-ik").hidden = !ikOffer;
  $("#ag-ik-why").hidden = !ikOffer;
  if (ikOffer) $("#ag-ik-why").textContent = t("agent.reconnect_ik_why");
}

// ---- agent layout: tabs and pages of buttons, a fixed row, the first camera on the stage
// The buttons never scroll: they are cut into pages that fit the room the panel has, and the
// tabs say what each page holds ("Arm left_hand", "Joints"). A tab is not an action, it only
// shows its page. An end effector's gripper buttons share the page of its arm moves (move, then
// grasp, with no tab between). Joints are one row each (name, where it is now, "-" and "+");
// when they need more than one page, their one tab gets a pager ("Previous", "2/4", "Next").
// "Other" (Hold) and "Episode" (report success / failure) are a fixed row at the bottom, the
// same place on every page. Rebuilt only when the groups, the language or the room change, so
// nothing moves under a pointer between polls.
const AG_FIXED = ["other", "episode"];
// The narrowest a tab may be (px) before the tabs take another row; at most AG_TAB_ROWS rows.
const AG_TAB_W = 128, AG_TAB_ROWS = 3;
const agTab = (g) => {
  const ee = g.title && g.title.args ? g.title.args.ee : "";
  if (g.id.startsWith("arm:")) return t("agent.tab.arm", { ee });
  if (g.id.startsWith("gripper:")) return t("agent.tab.gripper", { ee });
  if (g.fold) return g.title.args.part ? t("agent.tab.joints_of", { part: g.title.args.part }) : t("agent.tab.joints");
  return agText(g.title);
};
// short: the text on a joint button ("+5°"); the row names the joint, the full label
// ("elbow +5°") is its accessible name and tooltip.
const agBtn = (gi, bi, b, short) => {
  const full = esc(agText(b.label));
  return short == null ? `<button class="ag-btn" data-g="${gi}" data-b="${bi}">${full}</button>`
    : `<button class="ag-btn" data-g="${gi}" data-b="${bi}" aria-label="${full}" title="${full}">${esc(short)}</button>`;
};
const agStep = (b) => (b.args.d < 0 ? "−" : "+") + (b.label.args.cm != null ? `${b.label.args.cm} cm` : `${b.label.args.deg}°`);
const agSection = (title, body, cls = "") => `<section class="ag-block${cls ? " " + cls : ""}"><h2>${esc(title)}</h2>${body}</section>`;
// The end effector of an "arm:<ee>" or "gripper:<ee>" group, else "".
const agEe = (g) => (/^(arm|gripper):/.test(g.id) ? g.id.slice(g.id.indexOf(":") + 1) : "");
// ---- the gamepad: an arm's, a gripper's and the base's buttons laid out like a game controller
// Only the smallest step of each direction is shown (2 cm, 5°, 10 %, 0.25 m, 15°); the larger
// steps the server also sends stay agent actions (MCP) with no button here. A direction is known
// by its label key. The turn names say what the tool does (agent.pad.ee_* in i18n.js; signs
// checked in MuJoCo on the FR3 and both PiPER arms).
const AG_PAD = {
  move: [[null, "ee_forward", null, null, "ee_up"], ["ee_left", "dot", "ee_right", null, null],
    [null, "ee_back", null, null, "ee_down"]],
  turn: [[null, "ee_pitch_minus", null], ["ee_yaw_plus", "dot", "ee_yaw_minus"], [null, "ee_pitch_plus", null],
    ["ee_roll_minus", null, "ee_roll_plus"]],
  walk: [[null, "forward", null], ["left", "dot", "right"], [null, "back", null]],
  steer: [[null, null], ["turn_left", "turn_right"], [null, null]],
};
// A button's step (cm, degrees, %, m), to pick the smallest of each direction.
const agAmount = (b) => Math.abs(Number(b.label.args.cm ?? b.label.args.deg ?? b.label.args.pct ?? b.label.args.m ?? 0));
// The smallest-step button of each direction of a group: label key ("ee_forward") -> {bi, b}.
function agSmallest(g) {
  const pick = {};
  g.buttons.forEach((b, bi) => {
    const key = b.label.key.replace(/^agent\.btn\./, "");
    if (!pick[key] || agAmount(b) < agAmount(pick[key].b)) pick[key] = { bi, b };
  });
  return pick;
}
const AG_GAP = `<span class="ag-pad-gap"></span>`;
// One pad button: a short name on it ("Fwd", "Yaw+"); the full label (with its step) is its
// accessible name and tooltip. A direction the group lacks is an empty cell.
function agPadBtn(gi, pick, key, text) {
  const p = pick[key];
  if (!p) return AG_GAP;
  const shown = text != null ? text : t("agent.pad." + key), long = agText(p.b.label);
  // The tooltip and accessible name: the name on the button and the full label with its axis
  // and step ("Pitch− · Pitch −5° (y)"), or the full label alone when it already says the same.
  const full = esc(long.startsWith(shown) || shown === long ? long : `${shown} · ${long}`);
  return `<button class="ag-btn ag-pad-btn" data-g="${gi}" data-b="${p.bi}" aria-label="${full}" title="${full}">`
    + `${esc(shown)}</button>`;
}
// A grid of cells: rows of keys, "dot" the centre of a cross, null an empty cell.
const agPadGrid = (gi, pick, rows, cls) => `<div class="${cls}">${rows.map((r) => r.map((k) =>
  k === "dot" ? `<span class="ag-pad-dot" aria-hidden="true">●</span>` : k ? agPadBtn(gi, pick, k) : AG_GAP).join("")).join("")}</div>`;
const agPadPart = (title, body) => `<div class="ag-pad-part"><h3>${esc(title)}</h3>${body}</div>`;
// The step a part's title states: that of the first of its keys the group has.
const agPadStep = (pick, keys, arg) => { const k = keys.find((x) => pick[x]); return k ? pick[k].b.label.args[arg] : null; };
const AG_MOVES = ["ee_forward", "ee_back", "ee_left", "ee_right", "ee_up", "ee_down"];
const AG_TURNS = ["ee_yaw_plus", "ee_yaw_minus", "ee_pitch_plus", "ee_pitch_minus", "ee_roll_plus", "ee_roll_minus"];
// The line between two parts of a pad (move | turn, walk | steer).
const AG_SEP = `<span class="ag-pad-sep" aria-hidden="true"></span>`;
// An arm: "Move" (a cross, up / down beside it, level with forward / back) | "Turn" (a cross,
// roll under its left and right keys).
function agArmPad(g, gi) {
  const pick = agSmallest(g);
  const cm = agPadStep(pick, AG_MOVES, "cm"), deg = agPadStep(pick, AG_TURNS, "deg");
  const parts = [agPadPart(t("agent.pad.move", { cm }), agPadGrid(gi, pick, AG_PAD.move, "ag-mpad"))];
  if (deg != null) parts.push(agPadPart(t("agent.pad.turn", { deg }), agPadGrid(gi, pick, AG_PAD.turn, "ag-dpad")));
  return agSection(agText(g.title), `<div class="ag-pad">${parts.join(AG_SEP)}</div>`, "ag-arm");
}
// The base: "Walk" (a cross; a direction the robot cannot take is an empty cell) | "Turn"
// (its two keys level with the cross's middle row).
function agBasePad(g, gi) {
  const pick = agSmallest(g);
  const m = agPadStep(pick, ["forward", "back", "left", "right"], "m");
  const deg = agPadStep(pick, ["turn_left", "turn_right"], "deg");
  const parts = [];
  if (m != null) parts.push(agPadPart(t("agent.pad.walk", { m }), agPadGrid(gi, pick, AG_PAD.walk, "ag-dpad")));
  if (deg != null) parts.push(agPadPart(t("agent.pad.steer", { deg }), agPadGrid(gi, pick, AG_PAD.steer, "ag-steer")));
  return agSection(agText(g.title), `<div class="ag-pad base">${parts.join(AG_SEP)}</div>`, "ag-base");
}
// A gripper: one row, close / its opening (a bar, display only) / open. Under its arm it is
// "Gripper"; alone it names its end effector. compact (two arms side by side): "Close" and
// "Open" with no step on them; the tooltip has it.
function agGripRow(g, gi, named, compact) {
  const pick = agSmallest(g), ee = agEe(g);
  const btn = (key) => {
    const p = pick[key];
    if (!p) return AG_GAP;
    return agPadBtn(gi, pick, key, compact ? t(`agent.pad.${key}_short`) : t(`agent.pad.${key}`, { pct: p.b.label.args.pct }));
  };
  const name = named ? t("agent.pad.gripper_of", { ee: (g.title && g.title.args && g.title.args.ee) || ee }) : t("agent.pad.gripper");
  return `<section class="ag-block ag-grip-row${compact ? " compact" : ""}"><span class="ag-grip-name" title="${esc(name)}">${esc(name)}</span>`
    + btn("grip_close")
    + `<span class="ag-gbar" data-ee="${esc(ee)}" aria-hidden="true"><i></i></span>`
    + `<span class="ag-gv num" data-ee="${esc(ee)}">—</span>`
    + btn("grip_open") + `</section>`;
}
// What the pages are cut from: units of one or more sections that stay on one page (an arm and
// its gripper; any other group alone), and joint groups (rows, cut into pages of their own).
// pair: with exactly two arms and no base (a two-arm robot), one unit with both pads side by
// side (compact gripper rows), used instead of the two arm units when it fits (agBuild).
function agBlocks(groups) {
  const fixed = [], units = [];
  const grips = {};
  groups.forEach((g, gi) => { if (g.id.startsWith("gripper:")) grips[agEe(g)] = { g, gi }; });
  const arms = groups.filter((g) => g.id.startsWith("arm:")).length;
  groups.forEach((g, gi) => {
    if (AG_FIXED.includes(g.id)) { g.buttons.forEach((b, bi) => fixed.push(agBtn(gi, bi, b))); return; }
    if (g.id.startsWith("arm:")) {
      const gr = grips[agEe(g)], secs = [agArmPad(g, gi)];
      const u = { g, secs, tabs: [agTab(g)], ee: agEe(g) };
      if (gr) {
        const row = agGripRow(gr.g, gr.gi, false, false);
        secs.push(row);
        u.split = [{ g: gr.g, secs: [row], tabs: [agTab(gr.g)] }];
        u.compact = agGripRow(gr.g, gr.gi, false, true);
        gr.used = true;
      }
      units.push(u);
      return;
    }
    if (g.id.startsWith("gripper:")) {
      // A gripper with no arm buttons (its end effector has no pose): a row of its own.
      if (!groups.some((x) => x.id === "arm:" + agEe(g))) {
        units.push({ g, secs: [agGripRow(g, gi, true, false)], tabs: [agTab(g)] });
      }
      return;
    }
    if (g.id === "base") { units.push({ g, secs: [agBasePad(g, gi)], tabs: [agTab(g)] }); return; }
    if (!g.fold) {
      const cls = g.buttons.length <= 2 ? "ag-btns two" : "ag-btns";
      const body = `<div class="${cls}">${g.buttons.map((b, bi) => agBtn(gi, bi, b)).join("")}</div>`;
      units.push({ g, secs: [agSection(agText(g.title), body)], tabs: [agTab(g)] });
      return;
    }
    const rows = [];
    for (let bi = 0; bi < g.buttons.length; bi += 2) {
      const plus = g.buttons[bi], minus = g.buttons[bi + 1];
      const unit = plus.label.key.endsWith("_m") ? "cm" : "deg";
      rows.push(`<div class="ag-jrow"><span class="ag-jn ag-ext" title="${esc(plus.args.joint)}">${esc(plus.label.args.joint)}</span>`
        + `<span class="ag-jv num" data-joint="${esc(plus.args.joint)}" data-unit="${unit}">—</span>`
        + (minus ? agBtn(gi, bi + 1, minus, agStep(minus)) : "") + agBtn(gi, bi, plus, agStep(plus)) + "</div>");
    }
    units.push({ g, rows, tabs: [agTab(g)] });
  });
  let pair = null;
  if (arms === 2 && !groups.some((g) => g.id === "base")) {
    const two = units.filter((u) => u.g.id.startsWith("arm:"));
    const col = (u) => `<div class="ag-pair-col">${u.secs[0]}${u.compact || ""}</div>`;
    pair = { g: two[0].g, secs: [`<div class="ag-pair">${two.map(col).join("")}</div>`],
      tabs: [t("agent.tab.arms")], arms: two };
  }
  return { fixed, units, pair };
}
// One unit as the page shows it.
const agUnit = (u) => `<div class="ag-unit">${u.secs.join("")}</div>`;
// Cut the units into pages no taller than room (px), measured in the pages box itself. A joint
// group is one page whose rows are cut into sub-pages (`subs`), shown one at a time under a
// pager. A unit taller than a whole page (an arm and its gripper on a small window) is split.
function agPack(units, room) {
  const box = $("#ag-pages"), gap = 10, pages = [];
  const height = (html) => { box.innerHTML = html; return box.firstElementChild.offsetHeight; };
  let cur = null, used = 0;
  const open = () => { cur = { parts: [], tabs: [] }; pages.push(cur); used = 0; };
  // One part of the robot per page (move base, one arm and its gripper, skills), so a tab
  // names one thing; only the pieces of one unit split across pages share a tab name.
  const place = (u, h, more = false) => {
    if (!cur || cur.subs || !more || (cur.parts.length && used + gap + h > room)) open();
    cur.parts.push(agUnit(u)); cur.tabs.push(...u.tabs);
    used += (cur.parts.length > 1 ? gap : 0) + h;
  };
  for (const u of units) {
    if (!u.rows) {
      const h = height(agUnit(u));
      if (h <= room || !u.split) { place(u, h); continue; }
      const first = { g: u.g, secs: u.secs.slice(0, u.secs.length - u.split.length), tabs: u.tabs };
      place(first, height(agUnit(first)));
      for (const s of u.split) place(s, height(agUnit(s)), true);
      continue;
    }
    // Joints: a pager row on top when the rows need more than one sub-page.
    height(agSection(agText(u.g.title), u.rows.slice(0, 1).join("")));
    const sec = box.firstElementChild;
    const head = sec.querySelector("h2").offsetHeight + 6;
    const rowH = sec.querySelector(".ag-jrow").offsetHeight + 6;
    let per = Math.max(1, Math.floor((room - head) / rowH));
    if (u.rows.length > per) {
      box.innerHTML = agPager(1, 2);
      per = Math.max(1, Math.floor((room - head - box.firstElementChild.offsetHeight - 8) / rowH));
    }
    const n = Math.ceil(u.rows.length / per);
    open();
    cur.subs = [];
    for (let c = 0; c < n; c++) cur.subs.push(agSection(agText(u.g.title), u.rows.slice(c * per, (c + 1) * per).join("")));
    cur.tabs.push(...u.tabs);
  }
  box.innerHTML = "";
  return pages;
}
// The pager of a joints page: not an agent action (like a tab), it shows the next rows.
const agPager = (i, n) => `<div class="ag-pager"><button class="ag-pg" data-step="-1"${i <= 1 ? " disabled" : ""}>${esc(t("agent.pager_prev"))}</button>`
  + `<span class="ag-pg-at">${esc(t("agent.pager_at", { i, n }))}</span>`
  + `<button class="ag-pg" data-step="1"${i >= n ? " disabled" : ""}>${esc(t("agent.pager_next"))}</button></div>`;
// How many rows of tabs n pages need in the tabs box (0: no tabs, one page).
function agTabRows(n) {
  if (n <= 1) return 0;
  // The host's width: the tabs box may be hidden (0 wide) while the pages are cut.
  const per = Math.max(2, Math.floor($("#ag-groups").clientWidth / AG_TAB_W) || 2);
  return Math.min(AG_TAB_ROWS, Math.ceil(n / per));
}
// Lay the tabs out in `rows` rows (0: hidden), one per page.
function agTabsShow(pages, rows) {
  const tabs = $("#ag-tabs");
  tabs.hidden = !rows;
  tabs.style.setProperty("--tab-cols", String(Math.max(1, Math.ceil(pages.length / Math.max(1, rows)))));
  tabs.innerHTML = pages.map((pg, i) => {
    const label = esc(pg.tabs.join(" · "));
    return `<button class="ag-tab" data-page="${i}" title="${label}">${label}</button>`;
  }).join("");
}
function agBuild(groups) {
  const host = $("#ag-groups");
  // The room the panel has decides the pages: no room yet (the panel is not laid out), no build.
  const panel = $("#ov-agent");
  if (!panel || !panel.clientHeight) return;
  // Two arms and no base: a wide window gives the panel room for two pads (app.css .ag-two).
  const twoArms = groups.filter((g) => g.id.startsWith("arm:")).length === 2 && !groups.some((g) => g.id === "base");
  $("#page-overview").classList.toggle("ag-two", twoArms);
  const key = window.getLang() + JSON.stringify(groups) + panel.clientWidth + "x" + panel.clientHeight;
  if (host.dataset.key === key) return;
  const { fixed, units: armUnits, pair } = agBlocks(groups);
  let units = armUnits, pairH = 0;
  host.innerHTML = `<div class="ag-tabs" id="ag-tabs"></div><div class="ag-pages" id="ag-pages"></div>`
    + `<div class="ag-fixed" id="ag-fixed">${fixed.join("")}</div>`;
  $("#ag-fixed").hidden = !fixed.length;
  if (!$("#ag-pages").clientHeight && units.length) return;   // laid out next poll
  host.dataset.key = key;
  // Two arms side by side when both pads fit the panel's width and height (a wide window);
  // else one arm a page, as any other robot.
  if (pair) {
    const box = $("#ag-pages");
    box.innerHTML = agUnit(pair);
    const el = box.firstElementChild, wide = el.querySelector(".ag-pair");
    // The height is checked again against the room the tabs leave, once they are laid out.
    pairH = el.offsetHeight;
    const fits = wide.scrollWidth <= wide.clientWidth + 1 && pairH <= box.clientHeight - 2
      && !$$(".ag-pad-btn", el).some((b) => b.scrollWidth > b.clientWidth + 1);
    box.innerHTML = "";
    if (fits) {
      const i = units.indexOf(pair.arms[0]);
      units = units.filter((u) => !pair.arms.includes(u));
      units.splice(Math.max(0, i), 0, pair);
    }
  }
  // Room for a page: the pages box under the tabs. The tabs take rows for the pages, and the
  // pages fit the room the tabs leave: reserve the rows, pack, and if the pages need more rows,
  // reserve those and pack again. Rows only grow (to AG_TAB_ROWS), so this ends.
  const pack = () => {
    let pages = [], rows = 0, room = 0;
    for (let round = 0; round <= AG_TAB_ROWS; round++) {
      agTabsShow(pages.length > 1 ? pages : Array.from({ length: Math.max(2, rows * 2) }, () => ({ tabs: ["·"] })), rows);
      room = Math.max(120, $("#ag-pages").clientHeight) - 2;
      pages = units.length ? agPack(units, room) : [];
      const need = agTabRows(pages.length);
      if (need <= rows) break;
      rows = need;
    }
    return { pages, rows, room };
  };
  let { pages, rows, room } = pack();
  // The two arms side by side are one page that is never split: when the tabs leave too little
  // room for it, go back to one arm a page.
  if (pair && units.some((u) => u.arms) && pairH > room) { units = armUnits; ({ pages, rows } = pack()); }
  agTabsShow(pages, rows || agTabRows(pages.length));
  AG.pages = pages;
  if (AG.page >= pages.length) AG.page = 0;
  AG.sub = 0;
  $$("#ag-tabs .ag-tab").forEach((b) => b.addEventListener("click", () => { AG.page = +b.dataset.page; AG.sub = 0; agShowPage(); }));
  agShowPage();
}
function agShowPage() {
  const pg = AG.pages[AG.page];
  if (pg && pg.subs) {
    AG.sub = Math.min(Math.max(0, AG.sub || 0), pg.subs.length - 1);
    $("#ag-pages").innerHTML = (pg.subs.length > 1 ? agPager(AG.sub + 1, pg.subs.length) : "") + pg.subs[AG.sub];
  } else {
    $("#ag-pages").innerHTML = pg ? pg.parts.join("") : "";
  }
  $$("#ag-tabs .ag-tab").forEach((b) => {
    const on = +b.dataset.page === AG.page;
    b.classList.toggle("on", on); b.setAttribute("aria-selected", on ? "true" : "false");
  });
  agEnable();
  if (AG.state) agJointValues(AG.state);
}
// One listener on the host (pages are swapped in and out): agent buttons, and the joints pager.
function agClick(ev) {
  const pg = ev.target.closest(".ag-pg");
  if (pg) { if (!pg.disabled) { AG.sub = (AG.sub || 0) + +pg.dataset.step; agShowPage(); } return; }
  const el = ev.target.closest(".ag-btn");
  if (!el || el.disabled || !AG.state) return;
  const b = AG.state.groups[+el.dataset.g].buttons[+el.dataset.b];
  agentAction(b.kind, b.args);
}
// Agent buttons are off when the agent may not act; the tabs always work.
function agEnable() {
  const st = AG.state;
  if (!st || st.error) return;
  const off = !st.allowed || st.estopped || !st.agent_control || !!st.running || AG.busy || !!st.blocked;
  $$("#ag-groups .ag-btn").forEach((el) => (el.disabled = off));
}
function agJointValues(st) {
  const gv = st.gripper || {};
  $$("#ag-groups .ag-gbar").forEach((el) => {
    const v = gv[el.dataset.ee];
    el.firstElementChild.style.width = v == null ? "0" : `${Math.round(Math.max(0, Math.min(1, +v)) * 100)}%`;
  });
  $$("#ag-groups .ag-gv").forEach((el) => {
    const v = gv[el.dataset.ee];
    el.textContent = v == null ? "—" : (+v).toFixed(2);
  });
  const jv = st.joints || {};
  $$("#ag-groups .ag-jv").forEach((el) => {
    const v = jv[el.dataset.joint];
    el.textContent = v == null ? "—" : agNum(v, 1) + (el.dataset.unit === "cm" ? " cm" : "°");
  });
}
// The stage opens on a camera, not the 3D view, once per robot: the picture the model reads.
// The head camera, else a scene camera (describe's cameras_info role, hiRobot Camera.role), else
// the first one. A person may switch it from the rail; it is not switched back.
function agFirstCamera() {
  const s = S.session;
  if (!s || !S.ovTiles) return;
  const key = cfgName(s);
  if (AG.cam === key) return;
  AG.cam = key;
  const cams = [...S.ovTiles.keys()].filter((k) => k.startsWith("cam:"));
  const role = new Map((s.cameras_info || []).map((c) => [`cam:${c.name}`, c.role]));
  const first = cams.find((k) => role.get(k) === "head") || cams.find((k) => role.get(k) === "scene")
    || cams[0];
  if (first && S.ovActive === "3d") { S.ovActive = first; renderStage(); }
}

// With no robot session (a hiBench episode), the stage shows the run's camera frame or a note.
function agentStage() {
  const stage = $("#ov-stage");
  let tile = AG.benchTile;
  if (!tile) {
    tile = AG.benchTile = el("div", "ov-tile ov-bench-tile"); tile.id = "ov-bench-tile";
    const img = el("img"); img.id = "ag-cam-img"; img.alt = "";
    tile.append(img, mk("span", t("agent.no_camera"), "ag-cam-none"));
    tile.lastChild.id = "ag-cam-none"; tile.lastChild.dataset.i18n = "agent.no_camera";
  }
  // The stage still shows a robot's tiles (none of the episode's): the episode's take over.
  if (!$("#ag-cam-cap")) {
    const cap = el("div", "ov-stage-cap"); cap.append(mk("b", "")); cap.id = "ag-cam-cap";
    stage.classList.add("cam"); stage.replaceChildren(tile, cap);
    $("#ov-rail").replaceChildren(); $("#ov-rail").classList.add("empty");
    S.ovTiles = null;  // a robot connecting later rebuilds its own tiles
    FV.benchOn = false;
  }
}
// On a hiBench episode the picture is the run's monitor frame (GET /api/bench/live), not MCP.
async function agentBenchCamera() {
  try { AG.live = await api("/api/bench/live"); } catch (e) { AG.live = null; }
  if (S.session) return;  // a robot is connected: the stage shows its own sources
  agentStage();
  agentBenchForce(agentBenchCam());
  sync3d();
}
// The episode's whole world in 3D (the monitor's scene, GET /api/model): for people only, an
// agent account never gets it (it shows where every object is, which no camera gives).
const benchScene = () => !S.session && AG.bench && !agUser() && !!(AG.live && AG.live.scene);
const bench3dOn = () => AG.benchCam === "3d" && benchScene();
// The 3D tile of an episode (#ov-3d, where sync3d puts the viewer): built once, moved between
// the stage and the rail.
function bench3dTile() {
  if (!AG.tile3d) {
    AG.tile3d = el("div", "ov-tile m3d"); AG.tile3d.id = "ov-3d";
    AG.tile3d.append(el("div", "m3d-host"));
  }
  return AG.tile3d;
}
// The run's camera on the stage: the one picked from the rail, else the first; none while the
// 3D world is there.
function agentBenchCam() {
  const cams = (AG.live && AG.live.cameras) || [];
  const c = bench3dOn() ? null : cams.find((x) => x.name === AG.benchCam) || cams[0];
  const img = AG.benchTile && $("#ag-cam-img", AG.benchTile);
  if (img) {
    benchFrame(img, c);
    img.hidden = !c; $("#ag-cam-none", AG.benchTile).hidden = !!c;
  }
  return c;
}
// Point an <img> at a run camera's newest frame (its n changes with each new frame).
function benchFrame(img, c) {
  const want = c ? `/api/bench/live/frames/${encodeURIComponent(c.name)}?n=${encodeURIComponent(c.n)}` : "";
  if (img.dataset.src !== want) { img.dataset.src = want; if (want) img.src = want; else img.removeAttribute("src"); }
}
// The episode's rail in a fixed order (2026-12-20 user): the 3D world, each run camera, then
// the force view (``ft``, when the run has force sensors). A click puts that source on the
// stage and marks its thumbnail; nothing moves. A camera thumbnail keeps its own picture; the
// 3D and force ones show an icon while their single view is on the stage.
function benchThumb(id, pick) {
  let th = document.getElementById(id);
  if (!th) {
    th = el("button", "ov-thumb"); th.type = "button"; th.id = id;
    th.append(mk("span", "", "ov-thumb-cap"));
    th.addEventListener("click", () => { if (!th.classList.contains("on")) { pick(); agentBenchForce(agentBenchCam()); sync3d(); } });
  }
  return th;
}
function benchCamThumbs(c, ft) {
  const cams = (AG.live && AG.live.cameras) || [];
  const force = !!ft && !!AG.forceOnStage, on3d = !force && bench3dOn();
  const out = [];
  if (benchScene()) {
    const th = benchThumb("ov-bench-3d-thumb", () => { AG.benchCam = "3d"; AG.forceOnStage = false; });
    AG.icon3d ||= thumbIcon("3d");
    thumbShow(th, on3d ? AG.icon3d : bench3dTile(), t("m3d.scene"), on3d);
    out.push(th);
  }
  for (const x of cams) {
    const th = benchThumb("ov-bench-cam-" + x.name.replace(/[^A-Za-z0-9_-]/g, "_"),
      () => { AG.benchCam = x.name; AG.forceOnStage = false; });
    if (!th.querySelector("img")) { const im = el("img"); im.alt = ""; th.prepend(im); }
    thumbShow(th, th.firstChild, t("agent.camera", { name: x.name }), !force && !on3d && !!c && x.name === c.name);
    benchFrame(th.firstChild, x);
    out.push(th);
  }
  if (ft) {
    const th = benchThumb("ov-bench-thumb", () => { AG.forceOnStage = true; });
    AG.iconForce ||= thumbIcon("force");
    thumbShow(th, force ? AG.iconForce : ft, t("force.title"), force);
    out.push(th);
  }
  // One source alone that is already on the stage: a rail of its own stand-in says nothing.
  // One that is not (a scene or force with no camera: the stage says "No camera") stays, so
  // it can still be opened.
  return out.length > 1 || (out[0] && !out[0].classList.contains("on")) ? out : [];
}
// Fill the rail with ``items`` (thumbnails), keeping the ones already there.
function benchRail(items) {
  const rail = $("#ov-rail");
  const same = items.length === rail.children.length && items.every((x, i) => rail.children[i] === x);
  if (!same) rail.replaceChildren(...items);
  rail.classList.toggle("empty", !items.length);
}

async function agentAction(kind, args) {
  if (AG.busy) return;
  AG.busy = true; renderAgent();
  AG.err = null;
  try { await api("/api/agent/actions", { method: "POST", body: { kind, args } }); }
  // In the banner, not a toast: a toast would cover the buttons.
  catch (e) { AG.err = { text: errText(e), at: Date.now() }; }
  finally { AG.busy = false; pollAgent(); }
}
const agPost = async (path) => {
  try { await api(path, { method: "POST" }); } catch (e) { toast(errText(e), true); }
  pollAgent();
};
$("#ag-stop").addEventListener("click", () => agPost("/api/agent/stop"));
$("#ag-groups").addEventListener("click", agClick);
// The regions a screenshot must always show whole and uncovered (a layout check reads these
// marks); set here so index.html stays as it is.
for (const [sel, name] of [["#ov-stage", "camera"], ["#ov-agent-info .ag-status", "status"],
  [".ag-last", "last"], ["#ag-banner", "banner"], ["#ag-groups", "actions"], ["#ag-person", "person"],
  ["#ag-stop", "stop"], ["#btn-estop", "estop"]]) { const e = $(sel); if (e) e.dataset.agCore = name; }
// Reset after an e-stop, for people: in the agent layout the centred e-stop card (which would
// cover the camera) is hidden, so its Reset button is here too.
{
  const b = document.createElement("button");
  b.className = "btn"; b.id = "ag-reset"; b.dataset.i18n = "ov.reset"; b.textContent = t("ov.reset");
  b.hidden = true; b.addEventListener("click", doReset);
  $("#ag-end").after(b);
  $$("#ag-person > .btn").forEach((e) => (e.dataset.agPersonBtn = ""));
  // The status title says the dashed boxes are the robot's words (see .ag-ext).
  const h = $("#ov-agent-info .ag-status h2");
  const note = () => { h.dataset.note = t("agent.ext_note"); };
  note(); window.addEventListener("hiui:lang", note);
}
$("#ag-takeover").addEventListener("click", () => agPost("/api/takeover"));
$("#ag-handback").addEventListener("click", () => agPost("/api/agent/start"));
$("#ag-end").addEventListener("click", () => agPost("/api/agent/episode/end"));
$("#btn-veil-reset").addEventListener("click", doReset);
$("#btn-hold").addEventListener("click", () => act("/api/hold", {}, t("toast.hold")));

// ------------------------------------------------------------------ overview

// textOnly: a language switch; leave the camera streams open.
function renderOverview(textOnly = false) {
  const s = S.session;
  const modes = s.action_modes.join(" · ") || "—";
  // A narrow panel cuts long values with an ellipsis; the title keeps the full text.
  const v = (x) => `<b title="${esc(x)}">${x}</b>`;
  $("#ov-facts").innerHTML = `<h3>${t("nav.robot")}</h3><div class="kv">
    <span>${t("ov.config")}</span>${v(esc(cfgName(s)))}
    <span>${t("ov.kind")}</span>${v(kindLabel(s.kind) + (s.floating_base ? t("ov.floating") : ""))}
    <span>${t("nav.joints")}</span>${v(s.joints.length)}
    <span>${t("ov.control_hz")}</span>${v(`${s.control_hz} Hz`)}
    <span>${t("ov.action_modes")}</span>${v(modes)}
    <span>${t("ov.ees")}</span>${v(s.end_effectors.join(SEP()) || "—")}
    <span>${t("ov.driver")}</span>${v(s.simulated ? t("ov.driver_sim") : t("ov.driver_real"))}</div>`;
  renderOvAttitude();
  if (textOnly) { relabelOvTiles(); return; }
  buildOvTiles();
  renderStage();
}

// The overview media region is a Zoom-style stage + rail. Each source (the 3D model, keyed
// "3d", and one per camera, keyed "cam:<name>") is a tile element built once and cached, so a
// swap moves the existing node — the 3D canvas and the MJPEG <img> streams survive the move
// instead of restarting. buildOvTiles (re)builds the cache when the source set changes;
// renderStage lays the active tile on the stage and the rest in the rail.
const el = (tag, cls) => { const e = document.createElement(tag); if (cls) e.className = cls; return e; };
const mk = (tag, text, cls) => { const e = el(tag, cls); e.textContent = text; return e; };
// The panels this robot has and the tile keys that show, in page order (web/panels.js): the 3D
// model, the cameras (by role when the robot gives one), an RGB-D camera's depth view right after
// its colour one ("depth:<name>"), the force / tactile view, the readings of Observation.extra.
// Hidden: the config's defaults (sessionUi) or the person's choice (the panels menu).
function ovLayout() {
  const s = S.session;
  if (!s) return { all: [], shown: ["3d"] };
  const ctx = { depth: allDepthCams(s), force: allForceSensors(s), extra: (S.obs && S.obs.extra) || {} };
  return HiPanels.layout({ ...s, ui: sessionUi(s) }, ctx);
}
function tileKeys() {
  const s = S.session;
  S.ovDepth = s ? depthCams(s) : new Set();
  return ovLayout().shown;
}
function buildOvTiles() {
  const keys = tileKeys();
  const have = S.ovTiles && [...S.ovTiles.keys()].join("|") === keys.join("|");
  if (have) return;  // same sources: keep the tiles (and their live streams)
  const tiles = new Map();
  // 3D tile: the host app.js/sync3d look up by #ov-3d; the viewer canvas attaches into .m3d-host.
  const d3 = el("div", "ov-tile m3d"); d3.id = "ov-3d";
  d3.append(el("div", "m3d-host"));
  tiles.set("3d", { key: "3d", name: t("m3d.title"), el: d3 });
  for (const c of (S.session ? S.session.cameras : [])) {
    if (keys.includes(`cam:${c}`)) {  // hidden: no tile, so no stream asked for
      const tile = el("div", "ov-tile");
      tile.append(camView(c));
      tiles.set(`cam:${c}`, { key: `cam:${c}`, name: c, el: tile });
    }
    if (keys.includes(`depth:${c}`)) {  // an RGB-D camera: its depth view right after the colour one
      const dt = el("div", "ov-tile");
      dt.append(camView(c, true));
      tiles.set(`depth:${c}`, { key: `depth:${c}`, cam: c, name: t("ov.depth_of", { c }), el: dt });
    }
  }
  if (keys.includes("force")) {
    const fv = forceView();
    fv.setSensors(S.session.name, forceSensors(S.session));
    const ft = el("div", "ov-tile ov-force"); ft.append(fv.el);
    tiles.set("force", { key: "force", name: t("force.title"), el: ft, force: true });
  }
  if (keys.includes("readings")) {
    const rt = el("div", "ov-tile ov-readings"); rt.append(readingsView().el);
    tiles.set("readings", { key: "readings", name: t("panel.readings"), el: rt, readings: true });
  }
  // In the layout's order (role order for the cameras).
  S.ovTiles = new Map(keys.filter((k) => tiles.has(k)).map((k) => [k, tiles.get(k)]));
  // A config shown for the first time: the stage opens on the person's main view (the panels
  // menu), else the config's main camera, else the 3D model.
  const cfg = S.session ? cfgName(S.session) : "";
  if (S.ovCfg !== cfg) {
    S.ovCfg = cfg;
    const main = cfg ? HiPanels.mainKey(cfg, sessionUi(S.session)) : "";
    if (main && S.ovTiles.has(main)) S.ovActive = main;
  }
  if (!S.ovTiles.has(S.ovActive)) S.ovActive = "3d";
}
// The 3D view's caption after its name: how to drive it, and its reset-view button.
function m3dCapParts() {
  const rb = el("button", "ov-cap-reset"); rb.type = "button";
  rb.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="2.6" fill="currentColor" stroke="none"/></svg>`;
  rb.append(mk("span", t("m3d.reset")));
  rb.addEventListener("click", () => { if (M3.viewer) M3.viewer.reset(); });
  return [mk("span", t("m3d.hint"), "muted"), rb];
}
// An episode's stage caption: the source's name (and, for the 3D world, its controls).
function benchCap(cap, name, on3d) {
  const key = name + "|" + on3d;
  if (cap.dataset.key === key) return;
  cap.dataset.key = key; cap.replaceChildren(mk("b", name));
  if (on3d) cap.append(...m3dCapParts());
}
// Active tile -> stage; the others -> rail as clickable thumbnails (in tile order). Nodes are
// moved, not recreated. The 3D tile shows the live viewer wherever it sits; sync3d finds it.
function renderStage() {
  const stage = $("#ov-stage"), rail = $("#ov-rail");
  if (!S.ovTiles || !stage) return;
  const active = S.ovTiles.get(S.ovActive) || S.ovTiles.get("3d");
  // Caption over the stage names the source and, for 3D, how to drive it, ending in the 3D
  // view's reset-view button (on the home page it lives here, not over the scene's corner).
  const cap = el("div", "ov-stage-cap");
  cap.append(mk("b", active.name));
  if (active.key === "3d") cap.append(...m3dCapParts());
  // A depth view on the stage: its colour scale and nearest / farthest reading in the caption.
  if (active.cam) cap.insertAdjacentHTML("beforeend", depthBar(active.cam));
  // The force view on the stage: what it shows is the person's choice (the settings button).
  if (active.force) cap.append(forceOptsButton());
  // Which panels show and which one the page opens on: always in the caption, so a hidden
  // panel can be turned back on.
  if (S.session) cap.append(panelsButton());
  // Mark a camera on the stage: a framed image, clear of the floating panels. The 3D scene is
  // the default full-bleed layer.
  stage.classList.toggle("cam", active.key !== "3d" && !active.force && !active.readings);
  stage.classList.toggle("force", !!active.force);
  stage.classList.toggle("readings", !!active.readings);
  stage.replaceChildren(active.el, cap);
  // Every source keeps its own thumbnail in tile order (2026-12-20 user: no reordering on a
  // click). The one on the stage is marked and holds a stand-in: a second view of the same
  // camera, or an icon for the 3D and force views (one canvas each, now on the stage).
  const thumbs = [];
  for (const [key, tile] of S.ovTiles) {
    const on = key === active.key;
    if (!tile.th) {
      tile.th = el("button", "ov-thumb"); tile.th.type = "button";
      tile.th.append(mk("span", "", "ov-thumb-cap"));
      tile.th.addEventListener("click", () => { if (S.ovActive !== key) { S.ovActive = key; renderStage(); } });
    }
    thumbShow(tile.th, on ? stageStandIn(tile) : tile.el, tile.name, on);
    thumbs.push(tile.th);
  }
  // Only one source: it is on the stage, a rail of its own stand-in says nothing.
  const items = thumbs.length > 1 ? thumbs : [];
  const same = items.length === rail.children.length && items.every((x, i) => rail.children[i] === x);
  if (!same) rail.replaceChildren(...items);
  rail.classList.toggle("empty", items.length === 0);
  if (RV && S.ovTiles.has("readings")) RV.redraw();  // moved: its curves follow the new size
  sync3d();
  startDepthPoll();
}
// A rail thumbnail ``th`` (its caption span last) showing ``content``, named, marked when
// its source is the one on the stage.
function thumbShow(th, content, name, on) {
  if (th.firstChild !== content) th.replaceChildren(content, th.lastChild);
  th.title = name; th.setAttribute("aria-label", name); th.lastChild.textContent = name;
  th.classList.toggle("on", on); th.setAttribute("aria-pressed", String(on));
}
const THUMB_ICON = {
  "3d": `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><path d="M4 7.5l8 4.5 8-4.5M12 12v9"/></svg>`,
  force: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12h4l2-6 4 12 2-6h6"/></svg>`,
  readings: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 19h16M4 15l4-5 4 3 4-7 4 4"/></svg>`,
};
// What a thumbnail shows while its source is on the stage: an icon for the 3D and force views
// (they have one canvas each), else a second view of the same camera stream.
function thumbIcon(kind) {
  const t0 = el("div", "ov-tile ov-thumb-icon"); t0.innerHTML = THUMB_ICON[kind]; return t0;
}
function stageStandIn(tile) {
  if (tile.key === "3d" || tile.force || tile.readings) {
    return (tile.stand ||= thumbIcon(tile.force ? "force" : tile.readings ? "readings" : "3d"));
  }
  const depth = tile.key.startsWith("depth:"), c = depth ? tile.cam : tile.key.slice(4);
  if (!tile.stand) { tile.stand = el("div", "ov-tile"); tile.stand.append(camView(c, depth)); }
  // Back in the rail after a while away: the stream forgot the view (CAMS.all drops a view that
  // left the page); ask for it again and show the newest frame meanwhile.
  const v = tile.stand.firstChild, u = CAMS.url.get(v.dataset.view);
  CAMS.all.add(v); queueCamViews();
  if (u) { $("img", v).src = u; v.classList.remove("nofeed"); }
  return tile.stand;
}
// Language switch: refresh the captions without rebuilding tiles (keeps streams and the canvas).
function relabelOvTiles() {
  if (!S.ovTiles) return;
  const d3 = S.ovTiles.get("3d"); if (d3) d3.name = t("m3d.title");
  for (const tile of S.ovTiles.values()) if (tile.cam) tile.name = t("ov.depth_of", { c: tile.cam });
  const ft = S.ovTiles.get("force"); if (ft) ft.name = t("force.title");
  const rt = S.ovTiles.get("readings"); if (rt) rt.name = t("panel.readings");
  renderStage();
}

// ------------------------------------------------------------------ panels menu and readings

// One readings view for the page (web/panels.js): the numbers in Observation.extra.
let RV = null;
function readingsView() {
  if (!RV) RV = HiPanels.createReadingsView(t);
  return RV;
}
// The stage caption's "Panels" button and its menu: a checkbox per panel this robot has (the 3D
// model always shows) and the view the page opens on. Saved per config (hiui.layout.<config>).
const PM = { open: false };
function panelsButton() {
  const wrap = el("span", "panels-opts");
  const b = el("button", "ov-cap-reset"); b.type = "button"; b.id = "panels-btn";
  b.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="8" height="7" rx="1"/><rect x="13" y="4" width="8" height="7" rx="1"/><rect x="3" y="13" width="8" height="7" rx="1"/><rect x="13" y="13" width="8" height="7" rx="1"/></svg>`;
  b.append(mk("span", t("panel.menu")));
  const lay = ovLayout(), off = lay.all.filter((p) => p.hidden).length;
  if (off) b.append(mk("span", t("panel.n_hidden", { n: off }), "panels-off"));
  b.addEventListener("click", (e) => { e.stopPropagation(); PM.open = !PM.open; renderPanelsMenu(wrap); });
  wrap.append(b);
  renderPanelsMenu(wrap);
  return wrap;
}
function renderPanelsMenu(wrap) {
  const old = $(".force-menu", wrap); if (old) old.remove();
  $("#panels-btn", wrap).setAttribute("aria-expanded", String(PM.open));
  const s = S.session;
  if (!PM.open || !s) return;
  const cfg = cfgName(s), ui = sessionUi(s), lay = ovLayout();
  const m = el("div", "force-menu panel"); m.id = "panels-menu";
  m.addEventListener("click", (e) => e.stopPropagation());
  m.append(mk("h4", t("panel.show")));
  for (const p of lay.all) {
    const l = el("label", "force-opt"); const i = el("input"); i.type = "checkbox";
    i.checked = !p.hidden; i.dataset.panel = p.id; i.disabled = p.id === "3d";
    const n = p.keys.length > 1 ? ` (${p.keys.length})` : "";
    i.addEventListener("change", () => { HiPanels.setHidden(cfg, ui, p.id, !i.checked); panelsChanged(); });
    l.append(i, mk("span", t(p.label) + n)); m.append(l);
  }
  // The view the stage opens on when this config connects: the 3D model or a camera.
  m.append(mk("h4", t("panel.main")));
  const cur = HiPanels.mainKey(cfg, ui) || "3d";
  const views = [["3d", t("m3d.title")], ...(s.cameras || []).map((c) => [`cam:${c}`, c])];
  for (const [k, name] of views) {
    const l = el("label", "force-opt"); const i = el("input"); i.type = "radio"; i.name = "pm-main";
    i.value = k; i.checked = cur === k;
    i.addEventListener("change", () => {
      HiPanels.setMain(cfg, k === "3d" ? "" : k);
      if (S.ovTiles && S.ovTiles.has(k)) { S.ovActive = k; renderStage(); }
    });
    l.append(i, mk("span", name)); m.append(l);
  }
  wrap.append(m);
}
// A panel turned on or off: rebuild the tiles (the menu stays open) and the Cameras page.
function panelsChanged() {
  buildOvTiles(); renderStage();
  if (S.page === "cameras" && S.session) renderCams();
}
document.addEventListener("click", () => {
  if (!PM.open) return;
  PM.open = false;
  const w = $(".panels-opts"); if (w) renderPanelsMenu(w);
});
// The stream: the readings view follows obs.extra; the readings panel comes (or goes) when the
// robot starts (or stops) reporting numbers there.
function ovReadings(d) {
  if (!S.session) return;
  const has = HiPanels.numericKeys(d.extra).length > 0;
  if (has) readingsView().update(d.extra);
  if (S.page === "overview" && S.ovTiles && has !== S.ovTiles.has("readings")
      && !panelHidden(S.session).has("readings")) { buildOvTiles(); renderStage(); }
}

// ------------------------------------------------------------------ force and tactile

// One force view for the page (web/force.js), moved between the stage, the rail and the hiBench
// episode's stage like a camera tile. Its data: the robot's stream, or a hiBench run's monitor.
const FV = { view: null, menuOpen: false, benchOn: false };
const FORCE_KIND = { wrench: "force.kind_wrench", tactile: "force.kind_tactile" };
const FORCE_WRENCH = { arrows: "force.w_arrows", plot: "force.w_plot", numbers: "force.w_numbers" };
const FORCE_TACTILE = { grid: "force.t_grid", summary: "force.t_summary" };
function forceView() {
  if (!FV.view) FV.view = createForceView(t);
  return FV.view;
}
// The caption's settings button and its popover: which sensors show, wrench as arrows, curves or
// numbers (and whether torque shows), tactile as the whole array or a summary. Saved per robot
// in localStorage (hiui.force.<robot>), so each robot keeps its own choice.
function forceOptsButton() {
  const wrap = el("span", "force-opts");
  const b = el("button", "ov-cap-reset"); b.type = "button"; b.id = "force-opts-btn";
  b.append(mk("span", t("force.options")));
  b.setAttribute("aria-expanded", String(FV.menuOpen));
  b.addEventListener("click", (e) => { e.stopPropagation(); FV.menuOpen = !FV.menuOpen; renderForceMenu(wrap); });
  wrap.append(b);
  renderForceMenu(wrap);
  return wrap;
}
function renderForceMenu(wrap) {
  const old = $(".force-menu", wrap); if (old) old.remove();
  $("#force-opts-btn", wrap).setAttribute("aria-expanded", String(FV.menuOpen));
  if (!FV.menuOpen) return;
  const v = FV.view, o = { ...v.settings() }, sensors = v.sensors();
  const m = el("div", "force-menu panel"); m.id = "force-menu";
  m.addEventListener("click", (e) => e.stopPropagation());
  const set = (patch) => { v.setSettings({ ...o, ...patch }); Object.assign(o, patch); };
  const sec = (title) => { m.append(mk("h4", title)); };
  const radio = (name, val, label, cur, on) => {
    const l = el("label", "force-opt"); const i = el("input"); i.type = "radio"; i.name = name;
    i.value = val; i.checked = cur === val; i.addEventListener("change", () => on(val));
    l.append(i, mk("span", label)); m.append(l);
  };
  sec(t("force.sensors"));
  for (const s of sensors) {
    const l = el("label", "force-opt"); const i = el("input"); i.type = "checkbox";
    i.checked = !o.hidden.includes(s.name); i.dataset.sensor = s.name;
    i.addEventListener("change", () => set({ hidden: i.checked ? o.hidden.filter((x) => x !== s.name) : [...o.hidden, s.name] }));
    l.append(i, mk("span", `${s.name} · ${t(FORCE_KIND[s.kind])}`)); m.append(l);
  }
  if (sensors.some((s) => s.kind === "wrench")) {
    sec(t("force.wrench_as"));
    for (const [k, key] of Object.entries(FORCE_WRENCH)) radio("fw", k, t(key), o.wrench, (x) => set({ wrench: x }));
    const l = el("label", "force-opt"); const i = el("input"); i.type = "checkbox"; i.checked = o.torque;
    i.addEventListener("change", () => set({ torque: i.checked }));
    l.append(i, mk("span", t("force.show_torque"))); m.append(l);
  }
  if (sensors.some((s) => s.kind === "tactile")) {
    sec(t("force.tactile_as"));
    for (const [k, key] of Object.entries(FORCE_TACTILE)) radio("ft", k, t(key), o.tactile, (x) => set({ tactile: x }));
    // A hiBench run sends whole arrays only from a monitor opened with tactile_full=True.
    if (!S.session && AG.live && AG.live.hello && AG.live.hello.tactile_full === false) m.append(mk("p", t("force.no_full_bench"), "muted"));
  }
  wrap.append(m);
}
// The run's force sensors (hello.force_sensors) and readings (state.wrench, tactile,
// tactile_full): the force view as one more source, last in the rail; its thumbnail puts it on the stage.
function agentBenchForce(c) {
  const live = AG.live || {}, sensors = (live.hello && live.hello.force_sensors) || [];
  const on3d = bench3dOn();
  const camName = on3d ? t("m3d.scene") : c ? t("agent.camera", { name: c.name }) : t("agent.no_camera");
  const stage = $("#ov-stage");
  // The stage's picture: the 3D world when picked, else the run's camera. AG.benchTile, not a
  // lookup by id: while the 3D world is on the stage the camera tile is out of the document, and
  // replaceChildren(null) put the text "null" there (2026-12-21 user: blank stage after 3D).
  const tile = on3d ? bench3dTile() : AG.benchTile;
  if (!sensors.length) {
    if (FV.benchOn) { FV.benchOn = false; AG.forceOnStage = false; }
    const cap = $("#ag-cam-cap");
    if (stage.firstChild !== tile) stage.replaceChildren(tile, cap);
    stage.classList.toggle("cam", !on3d);
    benchCap(cap, camName, on3d);
    benchRail(benchCamThumbs(c));
    return;
  }
  const v = forceView();
  v.setSensors("bench:" + ((live.hello && live.hello.robot) || ""), sensors);
  v.update(live.state || {});
  let ft = $("#ov-bench-force");
  if (!ft) { ft = el("div", "ov-tile ov-force"); ft.id = "ov-bench-force"; }
  if (!ft.contains(v.el)) ft.replaceChildren(v.el);
  FV.benchOn = true;
  const onStage = !!AG.forceOnStage, big = onStage ? ft : tile;
  const cap = $("#ag-cam-cap") || el("div", "ov-stage-cap");
  cap.id = "ag-cam-cap";
  const name = onStage ? t("force.title") : camName;
  const key = name + "|" + onStage + "|" + FV.menuOpen;
  if (cap.dataset.key !== key) {
    cap.dataset.key = key; cap.replaceChildren(mk("b", name));
    if (onStage) cap.append(forceOptsButton());
    else if (on3d) cap.append(...m3dCapParts());
  }
  stage.classList.toggle("cam", !onStage && !on3d); stage.classList.toggle("force", onStage);
  if (stage.firstChild !== big) stage.replaceChildren(big, cap);
  benchRail(benchCamThumbs(c, ft));
  v.redraw();
}
document.addEventListener("click", () => {
  if (!FV.menuOpen) return;
  FV.menuOpen = false;
  const w = $(".force-opts"); if (w) renderForceMenu(w);
});

// Joint groups in body order, head to feet (the Joints UI's cards follow it).
// The quadruped legs and "gripper" come only from a declared group (hiRobot Joint.group).
const GROUP_ORDER = ["head", "left arm", "right arm", "arm", "left hand", "right hand", "hand",
  "gripper", "waist", "left leg", "right leg", "front left leg", "front right leg",
  "rear left leg", "rear right leg", "leg", "left wheel", "right wheel", "wheel", "joints"];
const groupRank = (g) => {
  // A part-prefixed group ("arm_a left arm") ranks by its limb, after the plain ones.
  const i = GROUP_ORDER.indexOf(g);
  if (i >= 0) return i;
  const j = GROUP_ORDER.findIndex((x) => g.endsWith(" " + x));
  return GROUP_ORDER.length + (j < 0 ? GROUP_ORDER.length : j);
};
// The info card's base attitude: roll / pitch / yaw beside the horizon. Built once;
// updateOverview fills the values. A fixed base never tilts, so its horizon would be a constant
// level ball: it is hidden and only "Fixed base" shows. The horizon starts level for each robot
// (the previous one's last tilt would linger until the first frame).
function renderOvAttitude() {
  const rpy = ["ov.roll", "ov.pitch", "ov.yaw"];
  const free = !!S.session.floating_base;
  $(".ov-info .attitude").classList.toggle("fixed", !free);
  $("#ov-rpy").innerHTML = free
    ? rpy.map((k, n) => `<span>${t(k)}</span><b class="num" data-k="${n}">—</b>`).join("")
    : `<span class="muted">${t("ov.fixed_base")}</span>`;
}

function updateOverview() {
  const o = S.obs; if (!o) return;
  // A fixed base keeps its level (hidden) horizon; frames still in flight from the previous
  // robot would otherwise tilt it again.
  const r = S.session && S.session.floating_base ? o.base_rpy : null;
  if (r) {
    $$("#ov-rpy b[data-k]").forEach((b) => { b.textContent = deg(r[+b.dataset.k]); });
    $("#horizon-g").setAttribute("transform",
      `rotate(${(-r[0] * 180 / Math.PI).toFixed(1)}) translate(0 ${(r[1] * 180 / Math.PI * 1.2).toFixed(1)})`);
  }
}

// Health reads out in the top bar (battery, max temperature, robot state). Battery and
// temperature always show, "—" when the robot does not report them (e.g. a sim). Joint faults
// are not shown on their own: they fold into the state, which turns red and names the faulty
// joints. The whole group is hidden without a session via body.has-session.
function updateHealth() {
  const st = S.status; if (!st) return;
  const b = st.battery;
  const soc = b && b.soc != null ? Math.round(b.soc * (b.soc <= 1 ? 100 : 1)) + "%" : t("common.na");
  $("#tbh-battery").querySelector("b").textContent = soc;
  $("#tbh-temp").querySelector("b").textContent =
    st.max_joint_temperature != null ? st.max_joint_temperature.toFixed(0) + " °C" : t("common.na");
  const faults = Object.keys(st.joint_faults || {});
  const bad = !!st.fault || faults.length > 0;
  const state = st.fault ? st.fault
    : faults.length ? t("h.joint_faults") + " " + faults.join(SEP())
    : t("common.ok");
  const el = $("#tbh-state");
  el.querySelector("b").textContent = state;
  el.classList.toggle("bad", bad);
  // Below desktop width the chips show only their icon, so the title carries the value.
  for (const [id, key] of [["#tbh-battery", "h.battery"], ["#tbh-temp", "h.max_temp"],
                           ["#tbh-state", "h.robot_state"]]) {
    const chip = $(id);
    chip.title = t(key) + ": " + chip.querySelector("b").textContent;
  }
}

// ------------------------------------------------------------------ joints

// Joint groups, name -> joint indices in joint order ("left arm", "waist", "arm", ...).
// A joint whose robot declares its limb (describe's "group", hiRobot Joint.group: "left_arm",
// "waist") goes in that group ("left_arm" -> "left arm"), prefixed by its part like a guessed one.
// The rest are guessed. First the part: the smallest non-root range in s.parts holding the joint, else a "prefix/"
// in its name (ALOHA "left/elbow"). Then the limb from the name. The side comes from the part
// ("left", "right") before the name ("left_"), so ALOHA's "right/left_finger" stays right.
// A fixed-base arm robot is all arm: each arm (with its gripper) is one group, since its joint
// names ("waist", "joint1") say nothing about limbs. With several parts, one that names no side
// prefixes its groups ("arm_a arm").
// The side a joint name gives: "left_" / "right_" in front, "_l" / "_r" at the end (EngineAI's
// J00_HIP_PITCH_L), or a bare "l" / "r" before a digit or "w" (Beni's L1, LW). base is lower case.
function nameSide(base) {
  const m = /^(left|right)_/.exec(base) || /_(left|right)$/.exec(base);
  if (m) return m[1];
  const c = (/_([lr])$/.exec(base) || /^([lr])(?:\d+|w)$/.exec(base) || [])[1];
  return c === "l" ? "left" : c === "r" ? "right" : "";
}
function groupsOf(s) {
  const fixedArm = s.kind === "arm" && !s.floating_base;
  const parts = Object.entries(s.parts || {}).filter(([p]) => p && p !== "(root)")
    .map(([p, v]) => [p, v.joints || [0, 0]]);
  const partOf = (i, n) => {
    let best = null;
    for (const [p, [a, b]] of parts) {
      if (i >= a && i < b && (!best || b - a < best[1])) best = [p, b - a];
    }
    if (best) return best[0];
    const k = n.lastIndexOf("/");
    return k > 0 ? n.slice(0, k) : "";
  };
  const nparts = new Set(s.joints.map((j, i) => partOf(i, j.name))).size;
  const groups = new Map();
  s.joints.forEach((j, i) => {
    const n = j.name, part = partOf(i, n);
    const base = n.slice(n.lastIndexOf("/") + 1).toLowerCase();
    const segs = part.toLowerCase().split(/[/_]/);
    const pside = segs.find((x) => x === "left" || x === "right") || "";
    const side = pside || nameSide(base);
    let limb;
    const declared = typeof j.group === "string" && j.group ? j.group.replace(/_/g, " ") : "";
    if (declared) limb = declared;
    else if (fixedArm) limb = "arm";
    else if (/hand|finger|thumb|index|middle|ring|pinky|gripper/.test(base)) limb = "hand";
    // A wheel turns without limit (Beni's LW / RW): its own card, apart from the leg.
    else if (/wheel/.test(base) || (s.floating_base && !j.limit && /^[lr]w$/.test(base))) limb = "wheel";
    else if (/hip|knee|ankle|thigh|shin/.test(base)) limb = "leg";
    // Bare side + number (Beni's L1 hip, L2 knee): a leg of a floating-base robot.
    else if (s.floating_base && /^[lr]\d+$/.test(base)) limb = "leg";
    else if (/shoulder|elbow|wrist|arm/.test(base)) limb = "arm";
    else if (/waist|torso|lumbar/.test(base)) limb = "waist";
    else if (/head|neck|gimbal/.test(base)) limb = "head";
    else limb = "joints";
    // Waist and head have no side. A declared group keeps its own ("left arm"); one without a
    // side ("arm" on each of two arms) takes the side the part or name gives, like a guessed one.
    const sided = /^(left|right|front|rear) /.test(limb);
    let g = sided || !side || limb === "waist" || limb === "head" ? limb : `${side} ${limb}`;
    if (part && !pside && nparts > 1) g = `${part.replace(/\//g, " ")} ${g}`;
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(i);
  });
  return groups;
}
// Group names from groupsOf ("left arm", "waist", ...) as group.left_arm, group.waist, ...
const groupLabel = (g) => { const k = "group." + g.replace(/ /g, "_"); return hasT(k) ? t(k) : g; };

// A joint's name inside its group: drops the part prefix ("left/") and side prefix ("left_")
// the group already names, a trailing "_joint" and a leading limb word the group repeats
// ("hand" in Left hand), then shows words with spaces, in Chinese through jt.w_<word>.
// "left_hip_pitch_joint" in "left leg" -> "hip pitch" (zh: jt.w_hip + jt.w_pitch). The raw name stays elsewhere.
function shortJointName(name, group = "") {
  const raw = String(name), g = String(group || "").toLowerCase();
  const side = (/^(left|right)\b/.exec(g) || [])[1];
  let n = raw, partSide = false;
  const slash = n.lastIndexOf("/");
  if (slash >= 0) {
    const pre = n.slice(0, slash).toLowerCase().replace(/[_/]/g, " ");
    partSide = !!side && pre.split(" ").includes(side);
    n = partSide || g.includes(pre) ? n.slice(slash + 1) : n.replace(/\//g, "_");
  }
  // Inside a part that names the side, a side word in the joint's own name is local to the part
  // (ALOHA's gripper is "left/left_finger" and "right/left_finger"): drop it too, so both read
  // "finger". Otherwise only the group's own side is dropped.
  if (side) {
    const sides = partSide ? "(left|right)" : side, c = partSide ? "[lr]" : side[0];
    n = n.replace(new RegExp(`^${sides}_`, "i"), "").replace(new RegExp(`_(${sides}|${c})$`, "i"), "");
  }
  // A leading index (EngineAI's "J00_"), a trailing "_joint"; "joint1" reads "joint 1".
  n = n.replace(/^j\d+_/i, "").replace(/_joint$/i, "").replace(/([a-z]{2,})(\d+)$/i, "$1_$2");
  let words = n.split(/[_\s]+/).filter(Boolean);
  const limb = g.split(" ").pop();
  if (words.length > 1 && words[0].toLowerCase() === limb) words = words.slice(1);
  if (!words.length) return raw;
  const zh = window.getLang() === "zh";
  let out = "", prevT = false;
  for (const w of words) {
    const k = `jt.w_${w.toLowerCase()}`, tr = hasT(k);
    const text = tr ? t(k) : w;
    out += out && !(zh && tr && prevT) ? " " + text : text;
    prevT = tr;
  }
  return out;
}

// Number with a sign slot (U+2212 minus, U+2007 figure space), so columns don't shift.
const signed = (v, d) => {
  const a = Math.abs(v).toFixed(d);
  return (v < 0 && +a !== 0 ? "−" : " ") + a;
};

// Joints page: one card per group (head to feet, GROUP_ORDER), each row on one line: short
// name, slider, measured position, target, velocity. Groups without a side span the row, so
// left and right limbs sit side by side in a two-column grid.
function buildJoints() {
  $("#grip-rows").dataset.names = "-";   // rebuilt with the next reading (a new robot)
  const s = S.session; const box = $("#joint-groups"); box.innerHTML = "";
  const groups = [...groupsOf(s)].sort((a, b) => groupRank(a[0]) - groupRank(b[0]));
  for (const [g, idx] of groups) {
    // Collapsed by default (2026-11-28 user): the group titles fit on one screen; open what you need.
    const det = document.createElement("details"); det.className = "jgroup"; det.dataset.group = g;
    const side = /^(left|right)\b/.exec(g); if (side) det.dataset.side = side[1];
    const gk = "group." + g.replace(/ /g, "_");
    det.innerHTML = `<summary><span class="caret" aria-hidden="true">▸</span><b${hasT(gk) ? ` data-i18n="${gk}"` : ""}>${esc(groupLabel(g))}</b><span
      class="sep" aria-hidden="true">·</span><span class="n">${idx.length}</span></summary>
      <div class="jhead"><span></span><span class="jh-track"></span><span class="num" data-i18n="jt.col_pos">${t("jt.col_pos")}</span><span
        class="num" data-i18n="jt.col_tgt">${t("jt.col_tgt")}</span><span class="num vel" data-i18n="jt.col_vel">${t("jt.col_vel")}</span></div>`;
    for (const i of idx) {
      const j = s.joints[i];
      const vlim = (s.velocity_joints || {})[j.name];
      if (vlim) { det.append(wheelRow(j, i, g, vlim)); continue; }
      const [lo, hi] = j.limit || [-Math.PI, Math.PI];
      const row = document.createElement("div"); row.className = "jrow"; row.dataset.i = i;
      row.dataset.name = j.name;
      row.innerHTML = `
        <span class="jn" title="${esc(j.name)}">${esc(shortJointName(j.name, g))}</span>
        <div class="track"><div class="bar"></div><div class="meas"></div>
          <input type="range" min="${lo}" max="${hi}" step="0.001" value="0" data-control aria-label="${esc(j.name)}">
          ${j.limit ? "" : `<span class="unknown" data-i18n-title="jt.no_limit" title="${t("jt.no_limit")}">?</span>`}</div>
        <span class="num pos">—</span><span class="num tgt muted">—</span><span class="num vel muted">—</span>`;
      const rng = $("input", row);
      rng.addEventListener("pointerdown", () => S.dragging.add(i));
      rng.addEventListener("pointerup", () => S.dragging.delete(i));
      rng.addEventListener("pointercancel", () => S.dragging.delete(i));
      rng.addEventListener("input", () => sendTarget(j.name, +rng.value));
      row.addEventListener("click", (e) => { if (e.target !== rng) selectJoint(i); });
      det.append(row);
    }
    box.append(det);
  }
  $("#joint-search").value = new URLSearchParams(location.search).get("q") || "";
  filterJoints();
  if (S.selJoint == null || S.selJoint >= s.joints.length) {
    const firstArm = s.joints.findIndex((j) => /elbow/.test(j.name));
    selectJoint(firstArm >= 0 ? firstArm : 0);
  }
}

// Grippers and hands: one opening slider per end effector with a reading (obs.gripper), sent
// to /api/gripper (Session.set_gripper). Made when the first reading comes; a G1 with Dex3
// hands gets one per hand, all its fingers together.
const gripPending = {}; let gripT = null;
function buildGrips() {
  const o = S.obs, box = $("#grip-rows");
  const names = Object.keys((o && o.gripper) || {}).sort();
  if (box.dataset.names === names.join(",")) return;
  box.dataset.names = names.join(","); box.innerHTML = "";
  $("#grip-box").hidden = !names.length || !S.session || S.session.mode === "view";
  for (const ee of names) {
    const row = document.createElement("div"); row.className = "grow"; row.dataset.ee = ee;
    row.innerHTML = `<span class="jn" title="${esc(ee)}">${esc(ee)}</span>
      <span class="muted gl" data-i18n="jt.grip_closed">${t("jt.grip_closed")}</span>
      <input type="range" min="0" max="1" step="0.01" value="1" data-control aria-label="${esc(ee)}">
      <span class="muted gl" data-i18n="jt.grip_open">${t("jt.grip_open")}</span>
      <span class="num pos">—</span>`;
    const rng = $("input", row);
    rng.addEventListener("pointerdown", () => (row.dataset.drag = "1"));
    for (const ev of ["pointerup", "pointercancel"]) rng.addEventListener(ev, () => delete row.dataset.drag);
    rng.addEventListener("input", () => sendGrip(ee, +rng.value));
    box.append(row);
  }
  updateChrome();   // the new sliders follow the lease (data-control)
}
function sendGrip(ee, v) {
  gripPending[ee] = v;
  if (gripT) return;
  gripT = setTimeout(async () => {
    const openings = { ...gripPending }; for (const k in gripPending) delete gripPending[k]; gripT = null;
    try { await personFirst("/api/gripper"); await api("/api/gripper", { method: "POST", body: { openings } }); }
    catch (e) { toast(errText(e), true); }
  }, 60);
}
function updateGrips() {
  buildGrips();
  const g = (S.obs && S.obs.gripper) || {};
  for (const row of $$("#grip-rows .grow")) {
    const v = g[row.dataset.ee], rng = $("input", row);
    $(".pos", row).textContent = v == null ? "—" : (+v).toFixed(2);
    if (!row.dataset.drag && v != null) rng.value = v;
  }
}

// Row names are localized words: refresh them when the language changes.
window.addEventListener("hiui:lang", () => {
  $$(".jgroup").forEach((det) => $$(".jrow", det).forEach((r) => {
    $(".jn", r).textContent = shortJointName(r.dataset.name, det.dataset.group);
  }));
});

// A velocity-driven joint (a wheel, session.velocity_joints): the slider is rad/s within
// ±limit, repeated to /api/joint_velocity every 0.1 s while held (the server drops it after
// 0.3 s, so a closed tab stops the wheel), and back to 0 on release.
const wheelHeld = {}; let wheelTimer = null;
function wheelRow(j, i, g, lim) {
  const row = document.createElement("div"); row.className = "jrow wheel"; row.dataset.i = i;
  row.dataset.name = j.name; row.dataset.vlim = lim;
  row.innerHTML = `
    <span class="jn" title="${esc(j.name)}">${esc(shortJointName(j.name, g))}</span>
    <div class="track" title="${esc(t("jt.wheel", { lim }))}"><div class="bar"></div><div class="meas"></div>
      <input type="range" min="${-lim}" max="${lim}" step="0.01" value="0" data-control aria-label="${esc(j.name)} rad/s"></div>
    <span class="num pos">—</span><span class="num tgt muted">—</span><span class="num vel muted">—</span>`;
  const rng = $("input", row);
  const release = () => {
    if (!(j.name in wheelHeld)) return;
    rng.value = 0; wheelHeld[j.name] = 0; wheelSend();
    delete wheelHeld[j.name];
    if (!Object.keys(wheelHeld).length) { clearInterval(wheelTimer); wheelTimer = null; }
  };
  rng.addEventListener("pointerdown", () => {
    wheelHeld[j.name] = +rng.value;
    if (!wheelTimer) wheelTimer = setInterval(wheelSend, 100);
  });
  rng.addEventListener("input", () => { if (j.name in wheelHeld) wheelHeld[j.name] = +rng.value; });
  for (const ev of ["pointerup", "pointercancel", "lostpointercapture", "blur"]) rng.addEventListener(ev, release);
  row.addEventListener("click", (e) => { if (e.target !== rng) selectJoint(i); });
  return row;
}
async function wheelSend() {
  if (!Object.keys(wheelHeld).length) return;
  try { await personFirst("/api/joint_velocity"); await api("/api/joint_velocity", { method: "POST", body: { velocities: { ...wheelHeld } } }); }
  catch (e) {
    for (const k in wheelHeld) delete wheelHeld[k];
    clearInterval(wheelTimer); wheelTimer = null; toast(errText(e), true);
  }
}

// Throttle slider targets to ~25 Hz per joint; the server rate-limits motion anyway.
const pending = {}; let flushT = null;
function sendTarget(name, v) {
  pending[name] = v;
  if (flushT) return;
  flushT = setTimeout(async () => {
    const targets = { ...pending }; for (const k in pending) delete pending[k]; flushT = null;
    try { await personFirst("/api/targets"); await api("/api/targets", { method: "POST", body: { targets } }); }
    catch (e) { toast(errText(e), true); }
  }, 40);
}

function filterJoints() {
  const q = $("#joint-search").value.toLowerCase();
  // Matches the raw name (left_hip_pitch_joint) and the shown short name, in either language.
  const hit = (r) => !q || (r.dataset.name || "").toLowerCase().replace(/_/g, " ").includes(q.replace(/_/g, " "))
    || $(".jn", r).textContent.toLowerCase().includes(q);
  $$(".jrow").forEach((r) => (r.style.display = hit(r) ? "" : "none"));
  $$(".jgroup").forEach((g) => {
    const any = $$(".jrow", g).some((r) => r.style.display !== "none");
    g.style.display = any ? "" : "none";
    // A search opens the groups it found something in, since they start collapsed.
    if (q && any) g.open = true;
  });
}
$("#joint-search").addEventListener("input", filterJoints);
$("#btn-align").addEventListener("click", () => act("/api/align", {}, t("toast.aligned")));
$("#btn-zero").addEventListener("click", async () => {
  if (!(await confirmReal(t("jt.zero"), t("cf.zero_body")))) return;
  const targets = {}, vj = S.session.velocity_joints || {};
  for (const j of S.session.joints) {
    if (vj[j.name]) continue;   // a wheel has no position to zero
    const [lo, hi] = j.limit || [-1, 1]; targets[j.name] = Math.min(Math.max(0, lo), hi);
  }
  act("/api/targets", { targets }, t("toast.zeroed"));
});

// ------------------------------------------------------------------ walking
// A whole-body-controlled robot (session.walking) walks instead of taking joint targets.
// While a key or pad button is held, [vx, vy, wz] (body frame) goes to /api/velocity every
// 0.1 s, as a fraction (the speed slider) of the robot's velocity_limits; the server drops a
// command older than 0.3 s, so a closed tab stops the walk. Letting go sends zeros, which the
// server turns into one hold(): the controller's own "stand".
const WALK_KEYS = { w: [0, 1], s: [0, -1], a: [1, 1], d: [1, -1], q: [2, 1], e: [2, -1] };
const walkHeld = new Set(); let walkTimer = null;
function walkVector() {
  const s = S.session, f = +$("#walk-speed").value, v = [0, 0, 0];
  for (const k of walkHeld) { const [axis, sign] = WALK_KEYS[k]; v[axis] += sign; }
  // velocity_limits is per axis [min, max]. The speed fraction c runs from the slowest the
  // robot walks that way (0, or min when min > 0, e.g. PM01's vx 0.4) up to max; backward
  // the same from min(max, 0) down to min.
  return v.map((x, i) => { const c = Math.max(-1, Math.min(1, x)) * f, [lo, hi] = s.velocity_limits[i];
    if (c > 0) { if (hi <= 0) return 0; const b = Math.max(lo, 0); return b + c * (hi - b); }
    if (c < 0) { if (lo >= 0) return 0; const b = Math.min(hi, 0); return b + c * (b - lo); }
    return 0; });
}
async function walkSend() {
  try { await personFirst("/api/velocity"); await api("/api/velocity", { method: "POST", body: { velocity: walkVector() } }); }
  catch (e) { walkHeld.clear(); walkStop(); toast(errText(e), true); }
}
function walkStart(k) {
  const s = S.session, o = S.obs;
  if (!s || !s.walking || !(o && o.control) || o.estopped || walkHeld.has(k)) return;
  walkHeld.add(k); $$(`[data-walk="${k}"]`).forEach((b) => b.classList.add("on"));
  walkSend();
  if (!walkTimer) walkTimer = setInterval(walkSend, 100);
}
function walkEnd(k) {
  if (!walkHeld.delete(k)) return;
  $$(`[data-walk="${k}"]`).forEach((b) => b.classList.remove("on"));
  if (walkHeld.size) walkSend(); else walkStop();
}
function walkStop() {
  clearInterval(walkTimer); walkTimer = null;
  $$("[data-walk]").forEach((b) => b.classList.remove("on"));
  if (S.session && S.session.walking && S.obs && S.obs.control) {
    api("/api/velocity", { method: "POST", body: { velocity: [0, 0, 0] } }).catch(() => {});
  }
}
const typing = (e) => /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) && e.target.type !== "range";
document.addEventListener("keydown", (e) => {
  const k = e.key.toLowerCase();
  if (!(k in WALK_KEYS) || typing(e) || e.ctrlKey || e.metaKey || e.altKey) return;
  if (!S.session || !S.session.walking) return;
  e.preventDefault(); walkStart(k);
});
document.addEventListener("keyup", (e) => walkEnd(e.key.toLowerCase()));
window.addEventListener("blur", () => { walkHeld.clear(); walkStop(); });
$$("[data-walk]").forEach((b) => {
  const k = b.dataset.walk;
  b.addEventListener("pointerdown", (e) => { e.preventDefault(); b.setPointerCapture(e.pointerId); walkStart(k); });
  for (const ev of ["pointerup", "pointercancel", "lostpointercapture"]) b.addEventListener(ev, () => walkEnd(k));
});

function selectJoint(i) {
  S.selJoint = i; S.history = [];
  $$(".jrow").forEach((r) => r.classList.toggle("sel", +r.dataset.i === i));
  $("#chart-name").textContent = S.session.joints[i].name;
}

function updateJoints() {
  const o = S.obs, s = S.session; if (!o || !o.joint_pos) return;
  for (const row of $$(".jrow")) {
    const i = +row.dataset.i, j = s.joints[i];
    if (row.dataset.vlim) { updateWheel(row, i, j); continue; }
    const [lo, hi] = j.limit || [-Math.PI, Math.PI];
    const q = o.joint_pos[i];
    const frac = q == null ? 0 : (q - lo) / (hi - lo);
    $(".meas", row).style.left = `calc(${(Math.min(Math.max(frac, 0), 1) * 100).toFixed(2)}% - 1px)`;
    $(".meas", row).classList.toggle("out", frac < 0 || frac > 1);
    $(".pos", row).textContent = q == null ? "—" : signed(q, 3);
    const tgt = o.target ? o.target[i] : null;
    $(".tgt", row).textContent = tgt == null ? "—" : signed(tgt, 3);
    const v = o.joint_vel ? o.joint_vel[i] : null;
    $(".vel", row).textContent = v == null ? "—" : signed(v, 2);
    const rng = $("input", row);
    if (!S.dragging.has(i) && tgt != null) rng.value = tgt;
    else if (!S.dragging.has(i) && q != null && !o.control) rng.value = q;
  }
  if (S.selJoint != null) {
    S.history.push([o.joint_pos[S.selJoint], o.target ? o.target[S.selJoint] : null]);
    if (S.history.length > 200) S.history.shift();
    drawChart();
  }
}

// A wheel row: the marker is the measured velocity on the ±limit track; target is the command.
function updateWheel(row, i, j) {
  const o = S.obs, lim = +row.dataset.vlim;
  const q = o.joint_pos[i], v = o.joint_vel ? o.joint_vel[i] : null;
  const cmd = o.joint_velocity_cmd ? o.joint_velocity_cmd[j.name] : null;
  const frac = v == null ? 0.5 : (v + lim) / (2 * lim);
  $(".meas", row).style.left = `calc(${(Math.min(Math.max(frac, 0), 1) * 100).toFixed(2)}% - 1px)`;
  $(".meas", row).classList.toggle("out", frac < 0 || frac > 1);
  $(".pos", row).textContent = q == null ? "—" : signed(q, 2);
  $(".tgt", row).textContent = cmd == null ? "—" : signed(cmd, 2);
  $(".vel", row).textContent = v == null ? "—" : signed(v, 2);
}

function drawChart() {
  // Backing store = CSS box x devicePixelRatio; draw in CSS pixels. Hidden (folded): skip.
  const c = $("#chart"), g = c.getContext("2d"), dpr = window.devicePixelRatio || 1;
  const W = c.clientWidth, H = c.clientHeight; if (!W || !H) return;
  const bw = Math.round(W * dpr), bh = Math.round(H * dpr);
  if (c.width !== bw || c.height !== bh) { c.width = bw; c.height = bh; }
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, W, H);
  const vals = S.history.flat().filter((v) => v != null);
  if (!vals.length) return;
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (hi - lo < 0.05) { lo -= 0.05; hi += 0.05; }
  const y = (v) => H - 14 - ((v - lo) / (hi - lo)) * (H - 28);
  const col = chartColors();
  g.strokeStyle = col.grid; g.lineWidth = 1;
  for (let k = 0; k <= 4; k++) { const yy = 14 + k * (H - 28) / 4; g.beginPath(); g.moveTo(0, yy); g.lineTo(W, yy); g.stroke(); }
  g.fillStyle = col.text; g.font = "11px sans-serif";
  g.fillText(hi.toFixed(3), 4, 11); g.fillText(lo.toFixed(3), 4, H - 2);
  const line = (k, color, dash) => {
    g.strokeStyle = color; g.lineWidth = 2; g.setLineDash(dash); g.beginPath();
    let started = false;
    S.history.forEach((p, n) => {
      if (p[k] == null) return;
      const x = (n / 199) * W;
      started ? g.lineTo(x, y(p[k])) : g.moveTo(x, y(p[k])); started = true;
    });
    g.stroke(); g.setLineDash([]);
  };
  line(1, col.target, [5, 4]); line(0, col.actual, []);
}
// Chart colours come from the theme (app.css); these are the dark theme's values.
function chartColors() {
  const cs = getComputedStyle(document.documentElement);
  const v = (name, dflt) => cs.getPropertyValue(name).trim() || dflt;
  return { grid: v("--chart-grid", "#2a313b"), text: v("--chart-text", "#8b95a3"),
    target: v("--chart-target", "#f0a33a"), actual: v("--chart-actual", "#4f8cff") };
}

// ------------------------------------------------------------------ cameras

// A camera's view, used by the home tiles and the Cameras page. Until it shows a frame it
// carries .nofeed and a "no frames yet" note with the reason: the simple sim renders no
// cameras; otherwise it waits for the first frame. session.cameras_with_frames picks the note
// when the server reports it.
// depth: the camera's depth image in false colour instead.
//
// Frames come on the WebSocket (CAMS below), not one MJPEG URL per view: a browser keeps only
// about six HTTP/1.1 connections per host, and six camera streams left none for the 3D view's
// three.js. Only views in the visible page are asked for.
function camView(c, depth = false) {
  const v = el("div", "camview nofeed");
  const img = el("img"); img.alt = depth ? `${c} depth` : c;
  const note = el("div", "cam-wait");
  const s0 = S.session;
  const list = s0 && (depth ? s0.cameras_with_depth : s0.cameras_with_frames);
  const seen = Array.isArray(list) ? list.includes(c) : null;
  const why = !seen && s0 && s0.sim_backend === "toy" ? "ov.no_frames_toy" : "ov.no_frames_wait";
  note.append(mk("b", t("ov.no_frames")), mk("span", t(why)));
  note.children[0].dataset.i18n = "ov.no_frames"; note.children[1].dataset.i18n = why;
  v.append(img, note);
  v.dataset.view = depth ? `depth:${c}` : c;
  CAMS.all.add(v);
  queueCamViews();
  return v;
}

// Camera views on the WebSocket: the page says which views it shows ({"type": "cameras",
// "views": [...]}) and the server sends each new frame as a binary message, a one-byte name
// length, the name ("<camera>" or "depth:<camera>"), then the JPEG.
const CAMS = { all: new Set(), asked: "", url: new Map(), queued: false };
// The views in the visible page; a view that has left the page (re-rendered) is forgotten.
function shownCamViews() {
  const want = new Set();
  for (const v of CAMS.all) {
    if (!v.isConnected) { CAMS.all.delete(v); continue; }
    if (!document.hidden && v.closest(".page.active")) want.add(v.dataset.view);
  }
  return [...want].sort();
}
function syncCamViews() {
  CAMS.queued = false;
  const views = S.session ? shownCamViews() : [];
  const key = views.join("\n");
  if (!ws || ws.readyState !== 1 || key === CAMS.asked) return;
  CAMS.asked = key;
  ws.send(JSON.stringify({ type: "cameras", views }));
}
// After the DOM changes (a page switch, tiles rebuilt): one request per task at most.
function queueCamViews() {
  if (CAMS.queued) return;
  CAMS.queued = true;
  setTimeout(syncCamViews, 0);
}
document.addEventListener("visibilitychange", queueCamViews);
function camFrame(buf) {
  const u8 = new Uint8Array(buf), n = u8[0];
  const view = new TextDecoder().decode(u8.subarray(1, 1 + n));
  const url = URL.createObjectURL(new Blob([u8.subarray(1 + n)], { type: "image/jpeg" }));
  const old = CAMS.url.get(view);
  CAMS.url.set(view, url);
  for (const v of CAMS.all) {
    if (v.dataset.view !== view) continue;
    $("img", v).src = url;
    v.classList.remove("nofeed");
  }
  if (old) URL.revokeObjectURL(old);
}

// The config's panel defaults ({hide: [panel ids], main_camera}): the server's `ui`, from
// presets.yaml (a featured config and its motion controls hide depth and force, 2026-12-20 / 21
// user); the person can turn them on from the panels menu.
const sessionUi = (s) => (s.ui && typeof s.ui === "object" ? s.ui : {});
// Panel ids hidden for this session: the person's choice (web/panels.js), else sessionUi's.
const panelHidden = (s) => HiPanels.hiddenIds(cfgName(s), sessionUi(s));
// What the robot has, before any hiding.
const allForceSensors = (s) => s.force_sensors || [];
// Cameras with depth: declared RGB-D, or seen giving a depth image.
const allDepthCams = (s) => new Set([...(s.depth_cameras || []), ...(s.cameras_with_depth || [])]);
// The force / tactile sensors and RGB-D cameras the pages show: none while their panel is hidden
// (the server still streams the readings).
const forceSensors = (s) => (panelHidden(s).has("force") ? [] : allForceSensors(s));
function depthCams(s) {
  if (panelHidden(s).has("depth")) return new Set();
  return allDepthCams(s);
}

// Under a depth view: the colour scale (near..far, the server's turbo colours) and the
// nearest / farthest reading in the latest image, from /api/cameras/<c>/depth once a second.
function depthBar(c) {
  return `<div class="depth-bar" data-depth="${esc(c)}">
    <div class="depth-scale"><span class="depth-near">—</span><i></i><span class="depth-far">—</span></div>
    <div class="depth-read muted"><span data-i18n="cam.depth_none">${t("cam.depth_none")}</span></div></div>`;
}

// Polls while a readout is on the visible page (the Cameras page, or a depth view on the home
// stage); stops by itself once none is.
let depthTimer = null;
const shownDepthBars = () => S.session
  ? $$(".depth-bar[data-depth]").filter((b) => b.isConnected && b.closest(".page.active")) : [];
function startDepthPoll() {
  if (depthTimer || !shownDepthBars().length) return;
  depthTimer = setInterval(pollDepth, 1000); pollDepth();
}
async function pollDepth() {
  const bars = shownDepthBars();
  if (!bars.length) { clearInterval(depthTimer); depthTimer = null; return; }
  for (const bar of bars) {
    let r;
    try { r = await api(`/api/cameras/${encodeURIComponent(bar.dataset.depth)}/depth`); }
    catch { continue; }  // no depth image yet (404), or the server is away: keep the last
    const m = (x) => `${x.toFixed(2)} m`;
    $(".depth-near", bar).textContent = m(r.near);
    $(".depth-far", bar).textContent = m(r.far);
    $(".depth-read", bar).textContent = r.min == null ? t("cam.depth_none")
      : t("cam.depth_range", { min: m(r.min), max: m(r.max), valid: Math.round(r.valid * 100) });
  }
}

function renderCams() {
  const s = S.session; const box = $("#cams");
  const rgbd = depthCams(s);
  box.innerHTML = s.cameras.length ? s.cameras.map((c) => rgbd.has(c) ? `
    <div class="cam panel rgbd" data-cam="${esc(c)}">
    <div class="cam-pair"><div class="cam-col" data-view="color"></div>
      <div class="cam-col" data-view="depth">${depthBar(c)}</div></div>
    <div class="cap"><b>${esc(c)}</b><span class="muted" data-i18n="cam.rgbd">${t("cam.rgbd")}</span></div></div>` : `
    <div class="cam panel" data-cam="${esc(c)}">
    <div class="cap"><b>${esc(c)}</b><span class="muted">MJPEG</span></div></div>`).join("")
    : `<div class="empty" data-i18n="cam.none">${t("cam.none")}</div>`;
  $$(".cam[data-cam]", box).forEach((tile) => {
    const c = tile.dataset.cam;
    const views = rgbd.has(c)
      ? [[$("[data-view=color]", tile), camView(c)], [$("[data-view=depth]", tile), camView(c, true)]]
      : [[tile, camView(c)]];
    for (const [host, v] of views) {
      host.prepend(v);
      v.addEventListener("click", () => tile.classList.toggle("big"));
    }
  });
  box.insertAdjacentHTML("beforeend", m3dTile());
  sync3d();
  startDepthPoll();
}

// ------------------------------------------------------------------ 3D model view
//
// The robot's MJCF drawn with three.js (vendored, imported on first use), posed by the
// server from the latest observation (/api/model/pose). One viewer: its canvas moves to the
// visible host (the Cameras tile or the Overview panel), so meshes load once.
//
// A failed request (the server restarting, no session yet, the network) is not "no model":
// the view says why and asks again (1 s, 2 s, ... 10 s) while it is visible. Only a
// browser without WebGL stops it for good.

const POSE_HZ = 15;
const RETRY_MS = [1000, 2000, 4000, 8000, 10000];
const M3 = { info: null, infoP: null, viewer: null, viewerP: null, polling: false,
  failed: null, error: null, tries: 0, retryT: null, retryMs: 0 };

const m3dTile = () => `<div class="cam panel m3d" id="cam-3d"><div class="m3d-host"></div>
  <div class="cap"><b data-i18n="m3d.title">${t("m3d.title")}</b><span class="muted" data-i18n="m3d.hint">${t("m3d.hint")}</span></div></div>`;

function resetModel3d() {
  M3.polling = false;
  clearTimeout(M3.retryT);
  if (M3.viewer) M3.viewer.dispose();
  M3.info = M3.infoP = M3.viewer = M3.viewerP = M3.failed = M3.error = M3.retryT = null;
  M3.tries = 0;
}

// Ask /api/model again (the stream is back after a restart, the model changed); the viewer
// stays if the model key is the same.
function refetchModel3d() {
  M3.polling = false;
  clearTimeout(M3.retryT);
  M3.info = M3.infoP = M3.error = M3.retryT = null; M3.tries = 0;
  sync3d();
}

// A request failed: say why, and try again after a growing wait.
function model3dFailed(e) {
  M3.error = e; M3.info = M3.infoP = null;
  M3.retryMs = RETRY_MS[Math.min(M3.tries, RETRY_MS.length - 1)]; M3.tries++;
  clearTimeout(M3.retryT);
  M3.retryT = setTimeout(() => { M3.retryT = null; sync3d(); }, M3.retryMs);
  sync3d();
}

function loadModelInfo() {
  if (M3.infoP) return;
  const p = M3.infoP = api("/api/model").then((info) => {
    if (M3.infoP !== p) return;
    if (M3.viewer && (!info.available || info.key !== M3.viewer.key)) {  // another model now
      M3.polling = false; M3.viewer.dispose(); M3.viewer = null;
    }
    M3.info = info; M3.error = null; M3.tries = 0; sync3d();
  }, (e) => { if (M3.infoP === p) model3dFailed(e); });
}

function buildViewer(info) {
  const p = M3.viewerP = makeViewer(info).then((v) => {
    if (M3.viewerP !== p || (M3.info && M3.info.key !== v.key)) {  // the session or model changed
      v.dispose();
      if (M3.viewerP === p) { M3.viewerP = null; sync3d(); }
      return;
    }
    M3.viewerP = null; M3.viewer = v; sync3d();
  }, (e) => {
    if (M3.viewerP !== p) return;
    M3.viewerP = null; console.error("3D view:", e);
    if (e.webgl) { M3.failed = e; sync3d(); } else model3dFailed(e);  // a mesh request: ask again
  });
}

// "Reason: file not found (missing_file)", the server's code translated where known.
function m3dReason(info) {
  const code = info.reason || "unknown", k = "m3d.why_" + code;
  return hasT(k) ? t("m3d.reason", { why: t(k), code }) : t("m3d.reason_raw", { code });
}
const m3dErrText = (e) => {
  const msg = errText(e) || "";
  return e.status ? `HTTP ${e.status}${msg && msg !== String(e.status) ? " · " + msg : ""}` : msg;
};

// A message in the view's slot: [class, text] lines, the first one the main one.
function m3dMsg(slot, lines) {
  M3.polling = false;
  const html = `<div class="m3d-msg muted">${lines.filter((l) => l[1]).map(([c, s]) =>
    `<span class="${c}">${esc(s)}</span>`).join("")}</div>`;
  if (slot.dataset.msg !== html) { slot.innerHTML = html; slot.dataset.msg = html; }
}
// Show the viewer in the visible host and poll poses while it is visible; else stop polling.
function sync3d() {
  if (!S.session && !benchScene()) { if (!S.session && M3.info && M3.info.scene) resetModel3d(); return; }
  const host = S.page === "cameras" ? $("#cam-3d") : S.page === "overview" ? $("#ov-3d") : null;
  if (!host) { M3.polling = false; return; }
  const slot = $(".m3d-host", host);
  if (M3.failed) { m3dMsg(slot, [["", t("m3d.failed")]]); return; }
  const info = M3.info;
  if (!info) {
    if (M3.error) {
      m3dMsg(slot, [["", t("m3d.error", { why: m3dErrText(M3.error) })],
        ["m3d-why", t("m3d.retry", { s: Math.round(M3.retryMs / 1000) })]]);
      if (!M3.retryT) loadModelInfo();  // the wait is over and the view is visible
      return;
    }
    loadModelInfo();
    if (!M3.viewer) { m3dMsg(slot, [["", t("m3d.loading")]]); return; }
    M3.polling = false; delete slot.dataset.msg; M3.viewer.attach(slot);  // keep the last pose shown
    return;
  }
  // No model: the panel stays and says why.
  if (!info.available) {
    m3dMsg(slot, [["", t("m3d.none")], ["m3d-why", m3dReason(info)], ["m3d-why m3d-detail", info.detail]]);
    return;
  }
  if (!M3.viewer) {
    m3dMsg(slot, [["", t("m3d.loading")]]);
    if (!M3.viewerP) buildViewer(info);
    return;
  }
  delete slot.dataset.msg;
  M3.viewer.attach(slot);
  if (!document.hidden && !M3.polling) { M3.polling = true; pollPose(M3.viewer); }
  if (document.hidden) M3.polling = false;
}
document.addEventListener("visibilitychange", sync3d);
window.addEventListener("hiui:theme", () => { if (M3.viewer) M3.viewer.theme(); });

// One loop at a time: a new one (after the view was hidden and shown) ends the old one.
async function pollPose(v) {
  const gen = M3.gen = (M3.gen || 0) + 1;
  const live = () => M3.polling && M3.viewer === v && M3.gen === gen;
  while (live()) {
    const t0 = performance.now();
    let wait = 1000 / POSE_HZ;
    try {
      const r = await api("/api/model/pose");
      if (!live()) return;
      if (r.key !== v.key) { refetchModel3d(); return; }  // another model now
      v.pose(r.pose);
    } catch (e) {
      if (!live()) return;
      if (e.status === 404) { refetchModel3d(); return; }  // no model now: /api/model says why
      wait = 1000;  // the server restarting, a dropped request: try again soon
    }
    await new Promise((res) => setTimeout(res, Math.max(0, wait - (performance.now() - t0))));
  }
}
// MuJoCo is z-up with [w, x, y, z] quaternions; the scene keeps z up (camera.up) and converts.
// Errors: a failed mesh request rejects with `status`; no WebGL rejects with `webgl` set.
async function makeViewer(info) {
  const THREE = await import("three");
  const { OrbitControls } = await import("/static/vendor/three/addons/controls/OrbitControls.js");
  const used = [...new Set(info.geoms.filter((g) => g.type === "mesh").map((g) => g.mesh))];
  const meshes = new Map();
  const fetchMesh = async (i) => {
    const r = await fetch(`/api/model/mesh/${i}?k=${encodeURIComponent(info.key)}`);
    if (!r.ok) { const e = new Error(`mesh ${i}`); e.status = r.status; throw e; }
    const buf = await r.arrayBuffer(), h = new DataView(buf);
    const nv = h.getUint32(0, true), nf = h.getUint32(4, true);
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(new Float32Array(buf, 8, nv * 3), 3));
    geo.setIndex(new THREE.BufferAttribute(new Uint32Array(buf, 8 + nv * 12, nf * 3), 1));
    geo.computeVertexNormals();
    meshes.set(i, geo);
  };
  try {
    for (let k = 0; k < used.length; k += 6) await Promise.all(used.slice(k, k + 6).map(fetchMesh));
  } catch (e) { meshes.forEach((g) => g.dispose()); throw e; }

  let renderer;
  try { renderer = new THREE.WebGLRenderer({ antialias: true }); } catch (e) {
    meshes.forEach((g) => g.dispose()); e.webgl = true; throw e;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  const canvas = renderer.domElement; canvas.className = "m3d-canvas";
  // The canvas and its "reset view" button move together between the hosts.
  const wrap = document.createElement("div"); wrap.className = "m3d-view";
  const btn = document.createElement("button");
  btn.type = "button"; btn.className = "m3d-reset";
  btn.dataset.i18nTitle = btn.dataset.i18nAriaLabel = "m3d.reset";
  btn.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="2.6" fill="currentColor" stroke="none"/></svg>`;
  const label = () => { btn.title = t("m3d.reset"); btn.setAttribute("aria-label", t("m3d.reset")); };
  wrap.append(canvas, btn);
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(40, 4 / 3, 0.02, 100);
  camera.up.set(0, 0, 1);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x445566, 1.6));
  const sun = new THREE.DirectionalLight(0xffffff, 1.6); sun.position.set(2, -3, 4); scene.add(sun);
  const axes = new THREE.AxesHelper(0.15);  // world x (red), y (green), z (blue) at the origin
  axes.material.depthTest = false; axes.renderOrder = 1; scene.add(axes);
  let grid = null, floor = { size: 4, cx: 0, cy: 0 };

  const geometry = (g) => {
    const [a, b, c] = g.size;
    switch (g.type) {
      case "mesh": return meshes.get(g.mesh);
      case "box": return new THREE.BoxGeometry(2 * a, 2 * b, 2 * c);
      case "sphere": return new THREE.SphereGeometry(a, 24, 16);
      case "ellipsoid": return new THREE.SphereGeometry(1, 24, 16).scale(a, b, c);
      case "capsule": return new THREE.CapsuleGeometry(a, 2 * b, 8, 16).rotateX(Math.PI / 2);
      case "cylinder": return new THREE.CylinderGeometry(a, a, 2 * b, 24).rotateX(Math.PI / 2);
      case "plane": return new THREE.PlaneGeometry(2 * (a || 1), 2 * (b || 1));
      default: return null;
    }
  };
  const bodies = info.bodies.map(() => { const o = new THREE.Group(); scene.add(o); return o; });
  for (const g of info.geoms) {
    const geo = geometry(g); if (!geo) continue;
    const [r, gr, b, al] = g.rgba;
    const mat = new THREE.MeshStandardMaterial({ color: new THREE.Color(r, gr, b), roughness: 0.65,
      metalness: 0.05, transparent: al < 1, opacity: al, side: g.type === "plane" ? THREE.DoubleSide : THREE.FrontSide });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.position.set(...g.pos);
    mesh.quaternion.set(g.quat[1], g.quat[2], g.quat[3], g.quat[0]);
    bodies[g.body].add(mesh);
  }

  const controls = new OrbitControls(camera, canvas);
  let queued = false;
  const render = () => {
    if (queued) return; queued = true;
    requestAnimationFrame(() => { queued = false; renderer.render(scene, camera); });
  };
  controls.addEventListener("change", render);

  const resize = () => {
    const w = canvas.clientWidth, h = canvas.clientHeight; if (!w || !h) return;
    renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix(); render();
  };
  const ro = new ResizeObserver(resize);

  // Colours from the theme (app.css): the camera tiles' background, the lines' colours.
  // The floor grid: 0.1 m cells under the robot, about 1.5 times its footprint (at least 1 m).
  const buildGrid = () => {
    const cs = getComputedStyle(document.documentElement);
    const v = (n, d) => cs.getPropertyValue(n).trim() || d;
    if (grid) { scene.remove(grid); grid.geometry.dispose(); grid.material.dispose(); }
    const n = Math.round(floor.size / 0.1);
    grid = new THREE.GridHelper(floor.size, n, new THREE.Color(v("--line-strong", "#3a4350")),
      new THREE.Color(v("--line", "#2a313b")));
    grid.rotation.x = Math.PI / 2;  // GridHelper lies in x-z; the floor here is x-y
    grid.position.set(floor.cx, floor.cy, 0);
    scene.add(grid);
  };
  const theme = () => {
    const cs = getComputedStyle(document.documentElement);
    scene.background = new THREE.Color(cs.getPropertyValue("--media-bg").trim() || "#000");
    buildGrid(); render();
  };
  theme();

  let framed = false;
  const frame = () => {  // look at the whole robot from its front-left; size the floor to it
    const box = new THREE.Box3();
    bodies.forEach((o) => box.expandByObject(o));
    if (box.isEmpty()) return;
    const c = box.getCenter(new THREE.Vector3()), size = box.getSize(new THREE.Vector3());
    const r = size.length() / 2;
    const d = r / Math.sin((camera.fov * Math.PI / 180) / 2) * 1.05;
    controls.target.copy(c);
    camera.position.copy(c).add(new THREE.Vector3(0.75, 0.55, 0.3).normalize().multiplyScalar(d));
    controls.update(); framed = true;
    // An even number of 0.1 m cells, centred on a 0.1 m line, so the lines meet the origin.
    floor = { size: Math.max(1, Math.ceil(1.5 * Math.max(size.x, size.y) / 0.2) * 0.2),
      cx: Math.round(c.x * 10) / 10, cy: Math.round(c.y * 10) / 10 };
    buildGrid(); render();
  };
  btn.addEventListener("click", frame);
  label();

  return {
    key: info.key,
    attach(slot) {
      if (wrap.parentElement === slot) return;
      ro.disconnect(); slot.replaceChildren(wrap); ro.observe(canvas); label(); resize();
    },
    pose(rows) {
      rows.forEach((p, k) => {
        const o = bodies[k]; if (!o || !p) return;
        o.position.set(p[0], p[1], p[2]); o.quaternion.set(p[4], p[5], p[6], p[3]);
      });
      if (!framed) frame();
      render();
    },
    theme,
    label,
    reset: frame,
    dispose() {
      ro.disconnect(); controls.dispose(); wrap.remove();
      scene.traverse((o) => { if (o.geometry) o.geometry.dispose(); if (o.material) o.material.dispose(); });
      renderer.dispose();
    },
  };
}

// ------------------------------------------------------------------ skills

function fieldFor(name, sch, req) {
  const label = `${name}${req ? " *" : ""}`;
  const desc = sch.description ? `<small class="muted">${sch.description}</small>` : "";
  if (sch.enum) return `<label class="field">${label}<select name="${name}">${sch.enum.map((v) => `<option>${v}</option>`).join("")}</select>${desc}</label>`;
  if (sch.type === "boolean") return `<label class="field check"><input type="checkbox" name="${name}"> ${label}${desc}</label>`;
  const type = sch.type === "number" || sch.type === "integer" ? "number" : "text";
  const attrs = [sch.minimum != null ? `min="${sch.minimum}"` : "", sch.maximum != null ? `max="${sch.maximum}"` : "",
    sch.type === "integer" ? `step="1"` : type === "number" ? `step="any"` : "",
    sch.default != null ? `value="${sch.default}"` : ""].join(" ");
  return `<label class="field">${label}<input type="${type}" name="${name}" ${attrs}>${desc}</label>`;
}

// A skill's output box -> the error it ended with, so a language switch can redraw the text.
const skillErr = new WeakMap();
function renderSkills() {
  const s = S.session, box = $("#skills");
  if (!s.skills.length) {
    box.innerHTML = `<div class="empty">${t("skill.none")}<br><span class="muted">${t("skill.none_hint")}</span></div>`;
    return;
  }
  box.innerHTML = "";
  for (const k of s.skills) {
    const props = (k.parameters && k.parameters.properties) || {};
    const req = new Set((k.parameters && k.parameters.required) || []);
    const card = document.createElement("form"); card.className = "skill panel";
    card.innerHTML = `<h2>${k.name}</h2><p>${k.description}</p>
      ${k.requires.length ? `<div class="req">${k.requires.map((r) => `<span class="tag" data-req="${esc(r)}">${t("skill.requires", { req: r })}</span>`).join("")}</div>` : ""}
      ${k.duration_s ? `<small class="muted" data-dur="${k.duration_s}">${t("skill.duration", { s: k.duration_s })}</small>` : ""}
      ${Object.entries(props).map(([n, sch]) => fieldFor(n, sch, req.has(n))).join("")}
      <div class="row"><button class="btn primary" data-control data-i18n="skill.run">${t("skill.run")}</button>
      <button type="button" class="btn stop" data-i18n="skill.stop">${t("skill.stop")}</button></div><pre class="out"></pre>`;
    card.addEventListener("submit", async (e) => {
      e.preventDefault();
      const args = {};
      for (const [n, sch] of Object.entries(props)) {
        const el = card.elements[n]; if (!el) continue;
        if (sch.type === "boolean") args[n] = el.checked;
        else if (el.value === "") continue;
        else args[n] = sch.type === "number" || sch.type === "integer" ? +el.value : el.value;
      }
      if (!(await confirmReal(t("skill.run_title", { name: k.name }), k.description))) return;
      const out = $(".out", card); out.textContent = t("skill.running"); out.dataset.running = "1";
      skillErr.delete(out);
      try { const r = await act(`/api/skills/${k.name}`, { args }); out.textContent = JSON.stringify(r.result, null, 1); }
      catch (err) { skillErr.set(out, err); out.textContent = errText(err); }
      finally { delete out.dataset.running; }
    });
    $(".stop", card).addEventListener("click", () => api("/api/skills", { method: "DELETE" }).then(() => toast(t("toast.skill_stopped"))));
    box.append(card);
  }
}

// ------------------------------------------------------------------ motion control page

// GET /api/motion for the current session (null: not fetched yet, or the server has no such
// route). Each fetch bumps motionSeq, so an answer that arrives for an older session is dropped.
let motionSeq = 0, motionP = null;
S.motion = null;

// Card title: a short name for the hiWBC profile.
function motionName(o) {
  if (o.id === "none") return t("motion.none_title");
  const p = o.profile || o.id;
  if (p.startsWith("sonic/")) return "SONIC";
  if (p.startsWith("unitree_loco/")) return "Unitree LSTM";
  if (p.startsWith("engineai_loco/")) return "EngineAI Loco";
  if (p.startsWith("roboparty_loco/")) return "RoboParty Loco";
  if (p.startsWith("beni_loco/")) return "Beni Loco";
  return p;
}
// "-0.8…1.0", or "±0.5" for a symmetric range; U+2212 for minus.
function motionRange(lo, hi) {
  const f = (v) => (v < 0 ? "\u2212" : "") + Math.abs(v).toFixed(1);
  return Math.abs(lo + hi) < 1e-9 ? "±" + f(hi) : f(lo) + "…" + f(hi);
}
function motionLimits(v) {
  if (!Array.isArray(v) || v.length < 3) return t("common.unknown");
  return ["vx", "vy", "wz"].map((k, i) => `${k} ${motionRange(+v[i][0], +v[i][1])}`).join(" · ");
}
// A joint count, worded "all N" when the list covers the whole robot.
function motionCount(names, allKey, nKey) {
  if (!Array.isArray(names)) return t("common.unknown");
  if (!names.length) return t("common.none");
  const dofs = S.session ? S.session.joints.length : 0;
  return t(names.length === dofs ? allKey : nKey, { n: names.length });
}
function motionFiles(m) {
  if (m == null) return `<span class="muted">${t("common.unknown")}</span>`;
  if (!m.length) return `<span class="okc">${t("motion.files_ok")}</span>`;
  const file = esc(String(m[0]).split(/[\\/]/).pop());
  const text = m.length === 1 ? t("motion.files_missing", { file })
    : t("motion.files_missing_n", { file, n: m.length - 1 });
  return `<span class="warnc" title="${esc(m.join("\n"))}">${text}</span>`;
}

function motionCard(o, m) {
  const cur = o.id === m.active, none = o.id === "none";
  const rows = [
    [t("motion.drives"), none ? "—" : esc(motionCount(o.joint_names, "motion.all_joints", "motion.n_joints"))],
    [t("motion.free"), esc(motionCount(o.free_joints, "motion.all_joints", "motion.n_joints"))],
  ];
  if (!none) rows.push([t("motion.limits"), esc(motionLimits(o.velocity_limits))],
    [t("motion.files"), motionFiles(o.missing_files)]);
  if (o.model_missing) {
    rows.push([t("motion.model"), `<span class="warnc" title="${esc(o.model_missing)}">${t("connect.no_model")}</span>`]);
  }
  rows.push([t("motion.config"), esc(none ? m.base || "—" : o.id)]);
  const btn = cur ? `<button class="btn" disabled>${t("motion.in_use")}</button>`
    : `<button class="btn primary" data-motion="${esc(o.id)}"${m.switchable && !o.model_missing ? "" : " disabled"}>${t("motion.switch")}</button>`;
  return `<div class="panel motion-card${cur ? " cur" : ""}">
    <h3>${esc(motionName(o))}${cur ? `<span class="tag">${t("motion.current")}</span>` : ""}</h3>
    <p class="muted">${none ? t(S.session && !S.session.floating_base ? "motion.none_desc_fixed"
      : "motion.none_desc") : esc(o.description || "")}</p>
    <div class="kv">${rows.map(([k, v]) => `<span class="k">${k}</span><span>${v}</span>`).join("")}</div>
    ${btn}</div>`;
}

// The nav item shows for a robot that has motion controls, or whose sibling config has them.
function motionNav() {
  const m = S.motion, s = S.session;
  const on = !!s && !!m && ((s.motion != null && !!m.base) || !!m.sibling);
  $$('.sidenav a[data-page="motion"]').forEach((a) => a.classList.toggle("motion-off", !on));
}

function loadMotion() {
  const seq = ++motionSeq;
  motionP = (async () => {
    let m = null;
    if (S.session) { try { m = await api("/api/motion"); } catch (e) { m = null; } }
    if (seq !== motionSeq) return;
    motionP = null; S.motion = m; motionNav();
    if (S.page === "motion") renderMotion();
  })();
}

function renderMotion() {
  const m = S.motion, box = $("#motion-cards"), banners = $("#motion-banners");
  $("#motion-sub").textContent = m && m.base ? t("motion.sub", { base: m.base }) : "";
  banners.innerHTML = "";
  box.innerHTML = m && m.options && m.options.length ? m.options.map((o) => motionCard(o, m)).join("")
    : `<div class="empty">${t(m ? "motion.empty" : "motion.loading")}</div>`;
  if (!m) return;
  if (m.sibling) {
    banners.insertAdjacentHTML("beforeend", `<div class="warn motion-banner"><span>${t("motion.hung")}</span>
      <button class="btn primary small" id="btn-motion-sibling" title="${esc(m.sibling)}">${t("motion.to_sibling")}</button></div>`);
    // A real robot needs its network interface: open the picker's dialog for the sibling.
    $("#btn-motion-sibling").addEventListener("click", (e) => {
      const c = S.configs.find((x) => x.name === m.sibling);
      if (S.session.mode !== "sim" && c) { openConnect(c, "motion"); return; }
      e.currentTarget.disabled = true; e.currentTarget.textContent = t("motion.switching");
      connectConfig(m.sibling, S.session.mode, {}, "motion");
    });
  }
  if (!m.switchable && m.reason === "real") {
    banners.insertAdjacentHTML("beforeend", `<div class="warn motion-banner"><span>${t("motion.real")}</span></div>`);
  }
  $$("[data-motion]", box).forEach((b) => b.addEventListener("click", () => switchMotion(b)));
}

async function switchMotion(b) {
  if (!confirm(t("motion.confirm"))) return;
  $$("#motion-cards [data-motion]").forEach((x) => (x.disabled = true));
  b.textContent = t("motion.switching");
  try {
    S.session = await api("/api/motion", { method: "POST", body: { id: b.dataset.motion } });
    onSession(); go("motion");
  } catch (e) { toast(errText(e), true); renderMotion(); }
}

// ------------------------------------------------------------------ audit log

const evLabel = (k) => (hasT("ev." + k) ? t("ev." + k) : k);
function updateLog() {
  const a = S.status && S.status.audit;
  $("#audit-counts").innerHTML = `<h3>${t("log.counts")}</h3><div class="kv">
    <span>${t("log.accepted")}</span><b>${a ? a.accepted : "—"}</b><span>${t("log.refused")}</span><b class="${a && a.refused ? "bad" : ""}">${a ? a.refused : "—"}</b>
    <span>${t("log.holder")}</span><b>${a && a.holder ? a.holder : t("common.none")}</b>
    <span>${t("log.last_refusal")}</span><b class="wrap">${a && a.last_refusal ? a.last_refusal : "—"}</b></div>`;
  $("#events").innerHTML = S.events.slice().reverse().slice(0, 200).map((e) => `
    <tr class="ev-${e.kind}"><td>${new Date(e.t * 1000).toLocaleTimeString(locale())}</td><td>${evLabel(e.kind)}</td>
    <td>${e.lease || t("log.direct")}${e.priority ? ` <small class="muted">${e.priority}</small>` : ""}</td>
    <td>${e.call || ""}</td><td>${e.detail || ""}</td></tr>`).join("")
    || `<tr><td colspan="5" class="muted">${t("log.empty")}</td></tr>`;
}

// ------------------------------------------------------------------ monitor

// Display thresholds only (colours); the alerts themselves come from the server.
const TEMP_YELLOW = 60, TEMP_RED = 70, TEMP_TOP = 8;
const nr = () => `<span class="muted">${t("mon.not_reported")}</span>`;
const isNum = (v) => typeof v === "number" && Number.isFinite(v);
const fmt = (v, d = 1, unit = "") =>
  (isNum(v) ? `<span class="tnum">${v.toFixed(d)}</span>${unit ? " " + unit : ""}` : nr());
// Milliseconds as an integer string; the unit sits outside the number box.
const ms = (s) => (isNum(s) ? String(Math.round(s * 1000)) : "—");
let monShowAll = false;

// Seconds since the last WebSocket message, or null before the first one / while logged out.
const wsAge = () => (S.lastMsg == null ? null : (performance.now() - S.lastMsg) / 1000);
const wsStalled = () => { const a = wsAge(); return a != null && a > 1; };

function renderMonitor() { updateMonLink(); updateMonCtl(); updateMonStatus(); renderAlerts(); }

// A translated string split around its {arg}: [text before, text after], escaped. Lets a
// number sit in its own fixed-width box inside a sentence such as "Last message {s} s ago".
const around = (key, arg) => {
  const s = t(key), m = "{" + arg + "}", i = s.indexOf(m);
  return i < 0 ? [esc(s) + " ", ""] : [esc(s.slice(0, i)), esc(s.slice(i + m.length))];
};
// A right-aligned number box with a fixed width in digits (w4 / w5 / w8); units go outside it.
const nbox = (w, cls = "") => `<span class="mon-n w${w}${cls ? " " + cls : ""}">—</span>`;

function updateMonWs() {
  const el = $("#mon-ws"); if (!el) return;
  const a = wsAge(), v = a == null ? "—" : a.toFixed(2), n = $(".mon-n", el);
  if (n.textContent !== v) n.textContent = v;
  el.className = wsStalled() ? "bad" : "";
}

// The Link section is built once per language and source list, then only has its texts and
// classes updated: it refreshes with every observation (~20 times a second).
const MON_LINK = { key: null, rows: {} };
function buildMonLink(names) {
  const [wsA, wsB] = around("mon.last_msg", "s"), [agoA, agoB] = around("mon.ago", "age");
  const row = (n) => `<tr data-src="${esc(n)}"><td class="mon-name" title="${esc(n)}">${esc(n)}</td>
    <td class="num">${nbox(5, "age")}<span class="u">ms</span></td><td class="num">${nbox(5, "hz")}</td>
    <td class="num">${nbox(8, "seq")}</td><td class="num"><span class="lim">${nbox(5)}<span class="u">ms</span></span><span
      class="muted nolim">${t("mon.no_limit")}</span></td></tr>`;
  $("#mon-link-body").innerHTML = `<div class="kv mon-kv">
    <span>${t("mon.ws")}</span><b id="mon-ws">${wsA}${nbox(5)}${wsB}</b>
    <span>${t("mon.loop")}</span><b id="mon-loop">${nbox(5, "hz")} / ${nbox(4, "chz")}<span class="u">Hz</span></b>
    <span>${t("mon.obs")}</span><b id="mon-obs"><span class="has">${agoA}${nbox(5)}<span class="u">ms</span>${agoB}</span><span
      class="none">${nr()}</span></b>
    <span class="mon-err">${t("mon.loop_error")}</span><b class="bad wrap mon-err" id="mon-err"></b></div>
    <h4>${t("mon.sources")}</h4>${names.length ? `<div class="scroll-x"><table class="events mon-table">
      <colgroup><col><col class="c-age"><col class="c-hz"><col class="c-seq"><col class="c-lim"></colgroup>
      <thead><tr><th>${t("mon.src_name")}</th><th class="num">${t("mon.src_age")}</th>
      <th class="num">${t("mon.src_hz")}</th><th class="num">${t("mon.src_seq")}</th>
      <th class="num">${t("mon.src_limit")}</th></tr></thead>
      <tbody>${names.map(row).join("")}</tbody></table></div>` : nr()}`;
  MON_LINK.rows = {};
  for (const tr of $$("#mon-link-body tr[data-src]")) MON_LINK.rows[tr.dataset.src] = tr;
}

function updateMonLink() {
  const o = S.obs, st = S.status || {}, body = $("#mon-link-body");
  if (!o) {
    MON_LINK.key = null;
    body.innerHTML = `<div class="muted">${t("mon.no_obs")}</div>`; return;
  }
  const src = o.sources || {}, rate = st.sources || {}, lim = st.limits || {};
  const names = Object.keys(src).sort();
  const key = window.getLang() + "|" + names.join("\n");
  if (key !== MON_LINK.key || !$("#mon-ws", body)) { buildMonLink(names); MON_LINK.key = key; }
  const set = (e, v) => { if (e.textContent !== v) e.textContent = v; };
  const cls = (e, c) => { if (e.className !== c) e.className = c; };

  const hz = o.loop_hz, chz = o.control_hz, loop = $("#mon-loop", body);
  cls(loop, isNum(hz) && isNum(chz) ? (hz < chz * 0.5 ? "bad" : hz < chz * 0.8 ? "warnc" : "") : "");
  set($(".hz", loop), isNum(hz) ? hz.toFixed(1) : "—");
  set($(".chz", loop), isNum(chz) ? String(Math.round(chz)) : "—");
  const obs = $("#mon-obs", body), known = isNum(o.obs_age);
  $(".has", obs).hidden = !known; $(".none", obs).hidden = known;
  if (known) set($(".mon-n", obs), ms(o.obs_age));
  $$(".mon-err", body).forEach((e) => (e.hidden = !o.error));
  set($("#mon-err", body), o.error ? String(o.error) : "");

  const stopped = new Set((st.alerts || []).filter((a) => a.key.startsWith("stopped:")).map((a) => a.key.slice(8)));
  for (const n of names) {
    const tr = MON_LINK.rows[n]; if (!tr) continue;
    const s = src[n], r = rate[n] || {}, l = lim[n];
    cls(tr, stopped.has(n) ? "bad" : isNum(l) && isNum(s.age) && s.age > l ? "warnc" : "");
    set($(".age", tr), ms(s.age));
    set($(".hz", tr), isNum(r.hz) ? r.hz.toFixed(1) : "—");
    set($(".seq", tr), s.seq == null ? "—" : String(s.seq));
    $(".lim", tr).hidden = !isNum(l); $(".nolim", tr).hidden = isNum(l);
    if (isNum(l)) set($(".lim .mon-n", tr), ms(l));
  }
  updateMonWs();
}

function tempRows(entries) {
  return entries.map(([n, c]) => {
    const known = isNum(c);
    const cls = !known ? "" : c > TEMP_RED ? "bad" : c > TEMP_YELLOW ? "warnc" : "okc";
    const frac = known ? Math.min(Math.max((c - 20) / (TEMP_RED + 10 - 20), 0), 1) : 0;
    return `<div class="trow ${cls}"><span class="tn" title="${esc(n)}">${esc(n)}</span>
      <div class="tbar"><i style="width:${(frac * 100).toFixed(1)}%"></i></div>
      <span class="num">${known ? c.toFixed(0) + " °C" : `<span class="muted">${t("common.unknown")}</span>`}</span></div>`;
  }).join("");
}

function updateMonStatus() {
  const st = S.status;
  if (!st) { $("#mon-health-body").innerHTML = $("#mon-safety-body").innerHTML = `<div class="muted">${t("mon.waiting")}</div>`; return; }
  const NR = nr(), sep = SEP();
  // Health.
  const b = st.battery;
  const bat = b ? `<div class="kv">
    <span>${t("h.battery")}</span><b>${fmt(b.soc, 0, "%")}</b><span>${t("mon.voltage")}</span><b>${fmt(b.voltage, 1, "V")}</b>
    <span>${t("mon.current")}</span><b>${fmt(b.current, 1, "A")}</b><span>${t("mon.temperature")}</span><b>${fmt(b.temperature, 0, "°C")}</b>
    <span>${t("ov.health")}</span><b>${fmt(b.health, 0, "%")}</b><span>${t("mon.cycles")}</span><b>${isNum(b.cycles) ? b.cycles : NR}</b></div>` : NR;
  const jt = st.joint_temperature;
  let joints = NR;
  if (jt && Object.keys(jt).length) {
    const all = Object.entries(jt).sort((x, y) => (isNum(y[1]) ? y[1] : -Infinity) - (isNum(x[1]) ? x[1] : -Infinity));
    const shown = monShowAll ? all : all.slice(0, TEMP_TOP);
    joints = tempRows(shown) + (all.length > TEMP_TOP ? `<button class="btn small" id="mon-temp-all">${
      monShowAll ? t("mon.hottest_only") : t("mon.show_all", { n: all.length })}</button>` : "");
  }
  const bt = st.board_temperature;
  const boards = bt && Object.keys(bt).length
    ? tempRows(Object.entries(bt).sort((x, y) => (y[1] ?? -Infinity) - (x[1] ?? -Infinity))) : NR;
  const jf = Object.entries(st.joint_faults || {});
  $("#mon-health-body").innerHTML = `<h4>${t("mon.battery")}</h4>${bat}
    <h4>${t("mon.joint_temp")} <span class="muted">${t("mon.hottest_first")}</span></h4><div class="temps">${joints}</div>
    <h4>${t("mon.board_temp")}</h4><div class="temps">${boards}</div>
    <div class="kv mon-gap"><span>${t("h.joint_faults")}</span><b class="${jf.length ? "bad wrap" : ""}">${jf.length
      ? jf.map(([n, c]) => `${esc(n)} 0x${Number(c).toString(16).toUpperCase()}`).join(sep) : t("common.none")}</b>
    <span>${t("mon.robot_fault")}</span><b class="${st.fault ? "bad wrap" : ""}">${st.fault ? esc(st.fault) : t("common.none")}</b></div>`;
  const tb = $("#mon-temp-all");
  if (tb) tb.addEventListener("click", () => { monShowAll = !monShowAll; updateMonStatus(); });

  // Safety and control (the 20 Hz part, #mon-ctl, is filled by updateMonCtl).
  const a = st.audit, safety = st.safety || {};
  const holders = a && a.holders ? Object.entries(a.holders) : [];
  const lr = a && a.last_refusal;
  const byLease = a && a.by_lease ? Object.entries(a.by_lease) : [];
  const c = st.command;
  const clip = isNum(c && c.clip_time)
    ? c.clip_time.toFixed(1) + (isNum(c.clip_duration) ? " / " + c.clip_duration.toFixed(1) : "") : "";
  const cmd = !c ? "—" : [c.mode, c.done == null ? "" : c.done ? t("mon.done") : t("mon.in_progress"),
    c.goal ? t("mon.goal", { goal: c.goal.map((v) => (+v).toFixed(2)).join(", ") }) : "",
    clip ? t("mon.clip", { t: clip }) : ""]
    .filter(Boolean).map(esc).join(" · ");
  const sc = safety.sim_check;
  const sim = sc ? `<div class="kv">
    <span>${t("mon.checked")}</span><b>${esc(String(sc.checked ?? "—"))}</b><span>${t("mon.rejected")}</span><b class="${sc.rejected ? "warnc" : ""}">${esc(String(sc.rejected ?? "—"))}</b>
    <span>${t("mon.errors")}</span><b class="${sc.errors ? "warnc" : ""}">${esc(String(sc.errors ?? "—"))}</b><span>${t("mon.skipped")}</span><b>${esc(String(sc.skipped ?? "—"))}</b>
    <span>${t("mon.failures_in_row")}</span><b class="${sc.failures_in_row ? "bad" : ""}">${esc(String(sc.failures_in_row ?? "—"))}</b>
    <span>p99</span><b>${isNum(sc.p99_ms) ? sc.p99_ms.toFixed(1) + " ms" : "—"}</b>
    <span>${t("mon.ee_mismatch")}</span><b>${esc(String(sc.ee_mismatch ?? "—"))}</b>
    <span>${t("mon.ee_error")}</span><b>${isNum(sc.ee_error_m) ? (sc.ee_error_m * 1000).toFixed(1) + " mm" : "—"}</b>
    <span>${t("mon.last_reason")}</span><b class="wrap">${sc.last_reason ? esc(sc.last_reason) : "—"}</b></div>`
    : `<span class="muted">${t("mon.no_sim_check")}</span>`;
  $("#mon-safety-body").innerHTML = `<div class="mon-cols">
    <div><div class="kv" id="mon-ctl"></div><div class="kv">
      <span>${t("mon.holders")}</span><b class="wrap">${!a ? NR : holders.length
        ? holders.map(([p, n]) => `${esc(n)} <span class="muted">${p ? esc(p) : t("mon.whole_body")}</span>`).join(sep)
        : a.holder ? esc(a.holder) : t("common.none")}</b>
      <span>${t("nav.skills")}</span><b>${st.skill_running == null ? NR : st.skill_running ? t("mon.skill_running") : t("mon.skill_idle")}</b>
      <span>${t("mon.command")}</span><b class="wrap">${cmd}</b></div></div>
    <div><h4>${t("mon.arbiter")}</h4>${a ? `<div class="kv">
      <span>${t("mon.accepted")}</span><b>${esc(String(a.accepted ?? "—"))}</b><span>${t("mon.rejected")}</span><b class="${a.refused ? "warnc" : ""}">${esc(String(a.refused ?? "—"))}</b>
      <span>${t("mon.last_refusal")}</span><b class="wrap">${lr ? `${esc(lr.lease || t("log.direct"))} ${esc(lr.call || "")} "${esc(lr.reason || "")}"` : "—"}</b>
      ${byLease.length ? `<span>${t("mon.by_lease")}</span><b class="wrap">${byLease.map(([n, v]) =>
        `${esc(n)} <span class="muted">${Object.entries(v).map(([k, x]) => `${esc(k)} ${esc(String(x))}`).join(" ")}</span>`).join("<br>")}</b>` : ""}
      </div>` : NR}</div>
    <div><h4>${t("mon.sim_check")}</h4>${sim}</div></div>`;
  updateMonCtl();
  updateMonObsExtra();
  // Vendor data.
  const ex = st.extra;
  $("#mon-extra").textContent = ex && Object.keys(ex).length ? JSON.stringify(ex, null, 2) : t("mon.not_reported");
}

// Observation.extra (numbers and small arrays the robot reports each tick, e.g. Beni's
// head_angular_velocity), labelled by key; hidden for a robot that reports none.
function updateMonObsExtra() {
  const box = $("#mon-obs-extra"); if (!box) return;
  const ex = (S.obs && S.obs.extra) || {}, keys = Object.keys(ex).sort();
  box.hidden = !keys.length;
  if (!keys.length) return;
  const fmt = (v) => (v == null ? "—" : typeof v === "boolean" ? String(v) : signed(+v, 3));
  $("#mon-obs-extra-body").innerHTML = `<div class="kv">${keys.map((k) => {
    const v = ex[k];
    return `<span>${esc(k)}</span><b class="wrap mono">${Array.isArray(v) ? v.map(fmt).join(" ") : fmt(v)}</b>`;
  }).join("")}</div>`;
}

function updateMonCtl() {
  const el = $("#mon-ctl"); if (!el) return;
  const o = S.obs || {}, s = S.session;
  const ctl = s && s.mode === "view" ? t("ctl.view") : o.control ? t("lease.held")
    : o.lease_note ? t("ctl.taken_note", { note: esc(o.lease_note) }) : t("lease.none");
  el.innerHTML = `<span>${t("estop.label")}</span><b class="${o.estopped ? "bad" : ""}">${o.estopped ? t("veil.title") : t("common.no")}</b>
    <span>${t("lease.short")}</span><b class="wrap ${!o.control && o.lease_note ? "warnc" : ""}">${ctl}</b>`;
}

// Alert bar (monitor page) and the alert count (status bar, monitor tab).
function renderAlerts() {
  const list = (S.session && S.status && S.status.alerts) || [];
  const red = list.filter((a) => a.level === "red"), yellow = list.filter((a) => a.level !== "red");
  const stall = wsStalled();
  const nRed = red.length + (stall ? 1 : 0), n = nRed + yellow.length;
  const sb = $("#sb-alerts");
  sb.classList.toggle("show", !!S.session && n > 0);
  sb.classList.toggle("red", nRed > 0);
  sb.innerHTML = `<span class="adot"></span>${n}`;
  sb.title = t("sb.alerts_count", { red: nRed, yellow: yellow.length });
  const nav = $('.sidenav a[data-page="info"]');
  if (n && S.session) { nav.dataset.alerts = n; nav.classList.toggle("alert-red", nRed > 0); }
  else { delete nav.dataset.alerts; nav.classList.remove("alert-red"); }
  if (S.page !== "info") return;
  const line = (a) => `<a class="al ${a.level === "red" ? "red" : "yellow"}" data-section="${esc(a.section || "")}">
    <span class="adot"></span>${esc(alertText(a))}</a>`;
  const lines = (stall ? `<a class="al red" data-section="link"><span class="adot"></span>${t("ws.stalled", { s: wsAge().toFixed(1) })}</a>` : "")
    + [...red, ...yellow].map(line).join("");
  const box = $("#mon-alerts");
  box.classList.toggle("ok", !n); box.classList.toggle("red", nRed > 0);
  box.innerHTML = n ? `<div class="al-counts"><span class="al red"><span class="adot"></span>${t("mon.red", { n: nRed })}</span>
    <span class="al yellow"><span class="adot"></span>${t("mon.yellow", { n: yellow.length })}</span></div><div class="al-list">${lines}</div>`
    : `<span class="al green"><span class="adot"></span>${t("common.ok")}</span>`;
  $$("a[data-section]", box).forEach((el) => el.addEventListener("click", () => {
    const sec = $("#mon-" + el.dataset.section); if (sec) sec.scrollIntoView({ behavior: "smooth", block: "start" });
  }));
}
$("#sb-alerts").addEventListener("click", () => go("info"));

// Client watchdog: the server pushes at 20 Hz, so > 1 s without a message means the data stopped.
setInterval(() => {
  const stall = wsStalled();
  $("#sb-stall").textContent = stall ? t("ws.stalled", { s: wsAge().toFixed(1) }) : "";
  if (stall !== S.stalled || stall) {
    S.stalled = stall;
    document.body.classList.toggle("ws-stall", stall);
    renderAlerts();
  }
  if (S.page === "info") updateMonWs();
}, 250);

// ------------------------------------------------------------------ live stream

function updateChrome() {
  const o = S.obs, s = S.session;
  const held = !!(o && o.control);
  $("#btn-claim").classList.toggle("held", held);
  const taken = !held && !!(o && o.lease_note);
  $("#btn-claim").classList.toggle("taken", taken);
  const agent = held && !!o.agent_control;
  $("#btn-claim").classList.toggle("agent", agent);
  $("#lease-text").textContent = agent ? t("lease.agent") : held ? t("lease.held")
    : taken ? t("lease.taken") : t("lease.none");
  $("#btn-claim").setAttribute("aria-checked", held && !agent ? "true" : "false");
  $("#btn-claim").title = agent ? t("lease.click_takeover") : held ? t("lease.click_release")
    : t("lease.click_claim");
  $$("[data-control]").forEach((el) => (el.disabled = !held || (o && o.estopped)));
  const walking = !!(s && s.walking);
  $("#jt-hint").textContent = !s ? "" : s.mode === "view" ? t("jt.hint_view")
    : walking ? (s.direct_joints.length ? t("jt.hint_wbc_free", { n: s.direct_joints.length, speed: s.max_speed })
      : t("jt.hint_wbc"))
    : held ? t("jt.hint_held", { speed: s.max_speed }) : t("jt.hint_none");
  $("#walk").hidden = !walking || s.mode === "view";
  // Under whole-body control only the free joints (direct_joints) take slider targets.
  if (walking) {
    const free = new Set(s.direct_joints);
    $$(".jrow").forEach((r) => {
      const rng = $("input", r); const own = !free.has(r.dataset.name);
      r.classList.toggle("wbc-owned", own);
      if (own) rng.disabled = true;
    });
    $("#btn-zero").disabled = true;
    // A direction the robot does not walk (a 0 limit, e.g. EngineAI's no backward step).
    $$("[data-walk]").forEach((b) => {
      const [axis, sign] = WALK_KEYS[b.dataset.walk], [lo, hi] = s.velocity_limits[axis];
      const off = (sign > 0 ? hi : -lo) <= 0;
      if (off) b.disabled = true;
      b.title = off ? t("walk.cannot") : t(b.dataset.i18nTitle);
    });
  }
  $("#walk-v").textContent = o && o.velocity ? o.velocity.map((x) => signed(x, 2)).join(" ") : "—";
  document.body.classList.toggle("estopped", !!(o && o.estopped));
  $("#estop-veil").classList.toggle("show", !!(o && o.estopped));
  $("#sb-conn").textContent = "● " + topRobot(s);
  $("#sb-hz").textContent = o && o.loop_hz ? t("sb.loop", { hz: o.loop_hz }) : "";
  $("#sb-lat").textContent = o && isNum(o.obs_age) ? t("sb.obs_age", { ms: Math.round(o.obs_age * 1000) }) : "";
  $("#sb-error").textContent = o && o.error ? o.error : "";
  $("#sb-error").title = o && o.error ? o.error : "";
  document.body.classList.toggle("has-error", !!(o && o.error));
}

let ws = null;
function connectStream() {
  if (ws && ws.readyState <= 1) return;  // already open or opening (after a second login)
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/stream`);
  ws.binaryType = "arraybuffer";  // camera frames (camFrame)
  // Back after being down (the server restarted): ask for the 3D model again. A new socket
  // starts with no camera views: ask for them again.
  ws.onopen = () => {
    if (S.wsDown && S.session) refetchModel3d();
    CAMS.asked = ""; syncCamViews();
  };
  ws.onmessage = (m) => {
    S.lastMsg = performance.now(); S.wsDown = false;
    if (typeof m.data !== "string") { camFrame(m.data); return; }
    const d = JSON.parse(m.data);
    if (d.type === "idle") {
      // A page that needs no robot (Data) stays open; the others go back to the picker.
      if (S.session) { S.session = null; onSession(); go(NO_ROBOT_PAGES.includes(S.page) || (S.page === "overview" && AG.bench) ? S.page : "connect"); }
      return;
    }
    if (d.type === "status") {
      S.status = d; S.events.push(...d.events); if (S.events.length > 1000) S.events.splice(0, S.events.length - 1000);
      updateHealth(); if (S.page === "log") updateLog();
      if (S.page === "info") updateMonStatus();
      renderAlerts();
      return;
    }
    S.obs = d; updateChrome();
    if (FV.view && S.session) FV.view.update(d);
    ovReadings(d);
    if (S.page === "overview") updateOverview();
    if (S.page === "info") { updateMonLink(); updateMonCtl(); updateMonObsExtra(); }
    // Joints updates on its own page, or when its UI is shown on the home stage.
    if (S.page === "joints" || S.page === "overview") { updateJoints(); updateGrips(); }
  };
  ws.onclose = (e) => {
    if (e.code === 4401) { S.lastMsg = null; showLogin(); return; }  // logged out: the login form starts it again
    S.wsDown = true;
    $("#sb-conn").textContent = "● " + t("sb.reconnecting"); setTimeout(connectStream, 1000);
  };
}

// ------------------------------------------------------------------ accounts

let loginTab = "login", firstAccount = false;
function showLogin() {
  document.body.classList.add("need-login");
  setLoginTab(firstAccount ? "register" : loginTab);
}
function setLoginTab(tab) {
  loginTab = tab;
  $$("#login-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
  const reg = tab === "register";
  $("#login").classList.toggle("first", reg && firstAccount);
  $("#login-submit").textContent = reg ? t("login.register") : t("login.login");
  $("#login-password").autocomplete = reg ? "new-password" : "current-password";
  loginHint = [!reg ? "login.hint_login" : firstAccount ? "login.hint_first" : "login.hint_register"];
  loginErr = null;
  renderLoginText();
}
// The login hint and error are kept as keys / errors so a language switch can redraw them.
let loginHint = ["login.hint_login"], loginErr = null;
function renderLoginText() {
  $("#login-hint").textContent = t(loginHint[0], loginHint[1]);
  $("#login-err").textContent = loginErr ? errText(loginErr) : "";
}
$$("#login-tabs button").forEach((b) => b.addEventListener("click", () => setLoginTab(b.dataset.tab)));
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("#login-name").value.trim(), password = $("#login-password").value;
  const btn = $("#login-submit");
  btn.disabled = true; loginErr = null; renderLoginText();
  try {
    if (loginTab === "register") {
      const u = await api("/api/auth/register",
        { method: "POST", body: { name, password, setup_code: $("#login-setup").value.trim() } });
      if (!u.approved) {
        firstAccount = false; setLoginTab("login");
        loginHint = ["login.registered", { name: u.name }]; renderLoginText();
        return;
      }
      firstAccount = false;
    }
    S.user = await api("/api/auth/login", { method: "POST", body: { name, password } });
    $("#login-password").value = "";
    document.body.classList.remove("need-login");
    onUser();
    await enter();
  } catch (err) {
    loginErr = err; renderLoginText();
  } finally { btn.disabled = false; }
});

function onUser() {
  const u = S.user;
  document.body.classList.toggle("admin", !!(u && u.admin));
  $("#user-name").textContent = u ? u.name : "";
  $("#account-name").textContent = u ? u.name + (u.admin ? t("users.admin_suffix") : "") : "";
}
async function logout() {
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  location.reload();
}
const closeUserMenu = () => $("#user-wrap").classList.remove("open");
$("#btn-user").addEventListener("click", (e) => { e.stopPropagation(); $("#user-wrap").classList.toggle("open"); });
document.addEventListener("click", (e) => { if (!e.target.closest("#user-wrap")) closeUserMenu(); });
$("#mi-users").addEventListener("click", () => { closeUserMenu(); go("users"); });
$("#mi-logout").addEventListener("click", () => { closeUserMenu(); logout(); });
$("#btn-users2").addEventListener("click", () => go("users"));
$("#btn-logout2").addEventListener("click", logout);

const esc = (t) => String(t).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
async function loadUsers() {
  let list;
  try { list = await api("/api/auth/users"); } catch (e) { toast(errText(e), true); return; }
  S.users = list; renderUsers();
}
function renderUsers() {
  const list = S.users || [];
  $("#users").innerHTML = list.map((u) => `<tr>
    <td><b>${esc(u.name)}</b></td><td>${u.admin ? t("users.admin") : u.role === "agent" ? t("users.role_agent") : t("users.user")}</td>
    <td>${u.approved ? t("users.approved") : `<span class="tag-wait">${t("users.waiting")}</span>`}</td>
    <td class="col-time">${new Date(u.created * 1000).toLocaleString(locale())}</td>
    <td><div class="users-actions">
      ${u.approved ? "" : `<button class="btn small primary" data-approve="${esc(u.name)}">${t("users.approve")}</button>`}
      ${u.name === S.user.name || u.admin ? "" : `<button class="btn small" data-role="${esc(u.name)}" data-to="${u.role === "agent" ? "user" : "agent"}">${t(u.role === "agent" ? "users.make_user" : "users.make_agent")}</button>`}
      ${u.name === S.user.name ? "" : `<button class="btn small" data-remove="${esc(u.name)}">${t("users.remove")}</button>`}
    </div></td></tr>`).join("");
  $$("[data-role]").forEach((b) => b.addEventListener("click", async () => {
    await act(`/api/auth/users/${encodeURIComponent(b.dataset.role)}/role`, { role: b.dataset.to });
    loadUsers();
  }));
  $$("[data-approve]").forEach((b) => b.addEventListener("click", async () => {
    await act(`/api/auth/users/${encodeURIComponent(b.dataset.approve)}/approve`, {}, t("toast.approved"));
    loadUsers();
  }));
  $$("[data-remove]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm(t("users.confirm_remove", { name: b.dataset.remove }))) return;
    try { await api(`/api/auth/users/${encodeURIComponent(b.dataset.remove)}`, { method: "DELETE" }); }
    catch (e) { toast(errText(e), true); return; }
    toast(t("toast.removed")); loadUsers();
  }));
}

// ------------------------------------------------------------------ data (recorded datasets)

// Works without a robot. GET /api/datasets: {configured, viz, datasets: [{name, frames, fps,
// robot_type, task, episodes, qc: {counts, episodes}}]}.
const QC_KEYS = { PASS: "qc.pass", FAIL: "qc.fail", UNREVIEWED: "qc.unreviewed" };
const DATA = { list: null, configured: true, viz: false, open: null, error: null };

async function fetchDatasets() {
  return api("/api/datasets");
}

// One row per dataset into tbody; a click on a loadable row calls onPick(dataset).
// Shared by the pages that list recordings (the Data page; a replay page later).
function renderDatasetRows(tbody, list, { selected = null, onPick = null } = {}) {
  tbody.innerHTML = list.map((d, i) => {
    if (d.error) {
      return `<tr class="ds-bad"><td><b>${esc(d.name)}</b></td><td colspan="3">
        <span class="tag bad">${t("data.cant_read")}</span></td></tr>`;
    }
    const secs = d.frames != null && d.fps ? (d.frames / d.fps).toFixed(1) : null;
    const qc = Object.entries((d.qc && d.qc.counts) || {}).filter(([, n]) => n > 0)
      .map(([v, n]) => `<span class="qc qc-${v.toLowerCase()}">${t(QC_KEYS[v] || "qc.unreviewed")}`
        + `${d.episodes > 1 ? " ×" + n : ""}</span>`).join(" ");
    return `<tr data-ds="${i}" class="${d.name === selected ? "on" : ""}">
      <td><b>${esc(d.name)}</b>${d.task ? `<div class="muted">${esc(d.task)}</div>` : ""}</td>
      <td>${esc(d.robot_type || "—")}</td>
      <td class="num">${d.frames != null ? esc(d.frames) : "—"}${secs ? `<div class="muted">${secs} s · ${esc(d.fps)} fps</div>` : ""}</td>
      <td>${qc || "—"}</td></tr>`;
  }).join("");
  if (onPick) {
    $$("tr[data-ds]", tbody).forEach((tr) => tr.addEventListener("click", () => onPick(list[+tr.dataset.ds])));
  }
}

async function loadDatasets() {
  try {
    const r = await fetchDatasets();
    Object.assign(DATA, { list: r.datasets, configured: r.configured, viz: r.viz, error: null });
  } catch (e) {
    DATA.error = e;
  }
  // The newest recording opens by itself the first time the page is shown.
  if (!DATA.open && DATA.viz && DATA.list) {
    const first = DATA.list.find((d) => !d.error);
    if (first) DATA.open = first.name;
  }
  renderDatasets();
}

const vizUrl = (name) => `/viz/local/${encodeURIComponent(name)}/episode_0?__theme=${window.getTheme()}`;

function renderDatasets() {
  const list = DATA.list || [];
  $("#data-count").textContent = DATA.list ? t("data.count", { n: list.length }) : "";
  renderDatasetRows($("#datasets"), list, { selected: DATA.open, onPick: (d) => openDataset(d.name) });
  const empty = $("#data-empty");
  empty.textContent = DATA.error ? errText(DATA.error)
    : !DATA.configured ? t("data.no_root") : !list.length ? t("data.none") : "";
  empty.hidden = !empty.textContent;
  const frame = $("#data-frame"), note = $("#data-frame-empty");
  const url = DATA.open && DATA.viz ? vizUrl(DATA.open) : null;
  $(".data-view").classList.toggle("off", !url);
  $("#data-open-name").textContent = DATA.open || "";
  $("#data-newtab").href = url || "#";
  note.textContent = !DATA.viz ? t("data.no_viz") : !url ? t("data.pick") : "";
  note.hidden = !note.textContent;
  // Load only on a change: setting the same src again would reload the visualizer.
  const want = url ? url.replace(/\?.*$/, "") : "";
  if (frame.dataset.ds !== want) {
    frame.dataset.ds = want;
    if (url) frame.src = url; else frame.removeAttribute("src");
  }
}

function openDataset(name) {
  DATA.open = name;
  renderDatasets();
}
$("#btn-data-reload").addEventListener("click", loadDatasets);

// ------------------------------------------------------------------ hiBench page
// Runs under the results directory (GET /api/bench/runs), read from hiBench's own files. A run
// still being written is reread every BENCH_POLL_MS while the page shows.

const BENCH = { runs: null, root: null, open: null, run: null, ended: "", task: null, error: null, timer: null };
const BENCH_POLL_MS = 3000;
const pct = (v) => (v == null ? "—" : (v * 100).toFixed(1) + "%");
const ciText = (ci) => (ci ? `${pct(ci[0])} – ${pct(ci[1])}` : "—");
const benchState = (s) => t("bench.st." + s);
const isoTime = (s) => {
  const d = s ? new Date(s) : null;
  return d && !isNaN(d) ? d.toLocaleString(locale()) : "—";
};

function startBenchPage() {
  if (!BENCH.timer) BENCH.timer = setInterval(() => {
    if (S.page !== "bench") return;
    loadBench(true);
    // While a run started here is going, its output every poll; otherwise now and then.
    const run = LAUNCH.info && LAUNCH.info.run;
    if ((run && run.state !== "ended") || ++LAUNCH.ticks % 10 === 0) loadLaunch();
  }, BENCH_POLL_MS);
  loadBench();
  loadLaunch();
}
function stopBenchPage() {
  if (BENCH.timer) { clearInterval(BENCH.timer); BENCH.timer = null; }
  stopLive();
}

async function loadBench(quiet = false) {
  try {
    const r = await api("/api/bench/runs");
    Object.assign(BENCH, { runs: r.runs, root: r.root, error: null });
    if (!BENCH.open && r.runs.length) BENCH.open = r.runs[0].id;
    if (BENCH.open) {
      const cur = r.runs.find((x) => x.id === BENCH.open);
      // Reread the open run only when it changed (a running one does each poll).
      if (!quiet || !BENCH.run || !cur || cur.modified !== BENCH.run.modified || cur.state === "running") {
        BENCH.run = cur ? await api("/api/bench/runs/" + BENCH.open.split("/").map(encodeURIComponent).join("/")) : null;
      }
    }
  } catch (e) { BENCH.error = e; }
  renderBench();
}

function renderBench() {
  const runs = BENCH.runs || [];
  $("#bench-count").textContent = BENCH.runs ? t("bench.count", { n: runs.length }) : "";
  $("#bench-root").textContent = BENCH.root ? t("bench.root", { dir: BENCH.root }) : "";
  $("#bench-runs").innerHTML = runs.map((r, i) => {
    const sm = r.summary || {};
    const prog = r.episodes_expected ? `${r.episodes} / ${r.episodes_expected}` : String(r.episodes);
    const macro = sm.complete ? pct(sm.macro_success_rate) : t("bench.partial");
    return `<tr data-run="${i}" class="${r.id === BENCH.open ? "on" : ""}">
      <td><b>${esc(r.benchmark || "?")}</b><div class="muted">${esc(r.id)}</div></td>
      <td>${esc(r.policy || "—")}</td>
      <td><span class="bench-st bench-st-${esc(r.state)}">${esc(benchState(r.state))}</span></td>
      <td class="num">${esc(prog)}</td><td class="num">${esc(macro)}</td>
      <td class="col-time">${esc(isoTime(r.started))}</td></tr>`;
  }).join("");
  $$("#bench-runs tr[data-run]").forEach((tr) => tr.addEventListener("click", async () => {
    const id = runs[+tr.dataset.run].id;
    if (id !== BENCH.open) { BENCH.open = id; BENCH.run = null; BENCH.task = null; await loadBench(); }
    // The details sit below the list (off screen on a laptop): bring them up.
    $("#bench-view").scrollIntoView({ behavior: "smooth", block: "start" });
  }));
  const empty = $("#bench-empty");
  empty.textContent = BENCH.error ? errText(BENCH.error) : BENCH.runs && !runs.length ? t("bench.none") : "";
  empty.hidden = !empty.textContent;
  renderBenchRun();
}

function renderBenchRun() {
  const r = BENCH.run, view = $("#bench-view");
  view.hidden = !r;
  if (!r) return;
  $("#bench-open-name").textContent = `${r.benchmark} · ${r.policy || "—"}`;
  $("#bench-open-meta").textContent = [r.host, isoTime(r.started), r.id].filter(Boolean).join(SEP());
  const sm = r.summary || {};
  const cards = [
    [t("bench.state"), benchState(r.state)],
    [t("bench.progress"), r.episodes_expected ? `${r.episodes} / ${r.episodes_expected}` : String(r.episodes)],
    [t("bench.tasks_done"), `${sm.tasks_complete ?? "—"} / ${sm.tasks_expected ?? "—"}`],
    [t("bench.micro"), sm.complete ? `${pct(sm.micro_success_rate)} (${ciText(sm.micro_ci95)})` : t("bench.partial")],
    [t("bench.macro"), sm.complete ? `${pct(sm.macro_success_rate)}${sm.macro_ci95 ? ` (${ciText(sm.macro_ci95)})` : ""}` : t("bench.partial")],
  ];
  if (r.schema_ok === false) cards.push([t("bench.schema"), t("bench.schema_bad", { v: r.schema_version })]);
  $("#bench-cards").innerHTML = cards.map(([k, v]) => `<div class="bench-card"><span class="muted">${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
  // A task row filters the episodes below to that task (click again: all of them).
  $("#bench-tasks").innerHTML = (r.tasks || []).map((tk) => `<tr data-task="${esc(String(tk.task_id))}"
    class="${String(tk.task_id) === BENCH.task ? "on" : ""}" title="${esc(t("bench.task_filter"))}">
    <td class="num">${tk.task_id}</td>
    <td>${esc(tk.name || "")}<div class="muted">${esc(tk.instruction || "")}</div></td>
    <td class="num">${esc(pct(tk.success_rate))}</td><td>${esc(ciText(tk.success_ci95))}</td>
    <td class="num">${tk.successes} / ${tk.episodes}${tk.expected != null && tk.expected !== tk.episodes ? ` <span class="muted">(${tk.expected})</span>` : ""}</td></tr>`).join("");
  const sel = $("#bench-ended");
  const counts = r.ended_counts || {};
  sel.innerHTML = `<option value="">${esc(t("bench.all_ended", { n: (r.per_episode || []).length }))}</option>`
    + Object.entries(counts).filter(([, n]) => n).map(([k, n]) =>
      `<option value="${esc(k)}"${BENCH.ended === k ? " selected" : ""}>${esc(endedText(k))} (${n})</option>`).join("");
  $$("#bench-tasks tr[data-task]").forEach((tr) => tr.addEventListener("click", () => {
    BENCH.task = BENCH.task === tr.dataset.task ? null : tr.dataset.task;
    renderBenchRun();
    if (BENCH.task != null) $("#bench-eps").closest("table").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }));
  const eps = (r.per_episode || []).filter((e) => (!BENCH.ended || e.ended === BENCH.ended)
    && (BENCH.task == null || String(e.task_id) === BENCH.task));
  $("#bench-task-on").hidden = BENCH.task == null;
  $("#bench-task-on").textContent = BENCH.task == null ? "" : t("bench.task_on", { task: BENCH.task });
  $("#bench-eps").innerHTML = eps.map((e) => `<tr>
    <td class="num">${e.task_id}</td><td class="num">${e.trial}</td><td class="num">${e.seed ?? "—"}</td>
    <td>${e.success ? `<b class="ok">${esc(t("bench.success"))}</b>` : esc(t("bench.fail"))}
      ${e.error ? `<div class="err">${esc(e.error)}</div>` : ""}${e.self_summary ? `<div class="muted">${esc(t("bench.self", { s: e.self_summary }))}</div>` : ""}</td>
    <td>${esc(endedText(e.ended))}</td><td class="num">${e.steps ?? "—"}</td>
    <td class="num">${e.wall_s == null ? "—" : e.wall_s.toFixed(1)}</td></tr>`).join("");
}
const endedText = (k) => (k && hasT("bench.end." + k) ? t("bench.end." + k) : k || "—");

// Start one hibench run (POST /api/bench/launch); its output and state come with each poll.
const LAUNCH = { info: null, error: null, busy: false, suite: "", ticks: 0 };
async function loadLaunch(refresh = false) {
  try {
    const r = refresh ? await api("/api/bench/launch/suites", { method: "POST" }) : null;
    LAUNCH.info = await api("/api/bench/launch");
    if (r) Object.assign(LAUNCH.info, r);
    noteLaunch(LAUNCH.info);
    LAUNCH.error = null;
  } catch (e) { LAUNCH.error = e; LAUNCH.info = null; }
  renderLaunch();
}
// "a=1 b=x" -> {a: 1, b: "x"}; a value that reads as JSON (number, true, null) is sent as such.
function parseKv(text) {
  const out = {};
  for (const part of text.trim().split(/\s+/).filter(Boolean)) {
    const i = part.indexOf("=");
    if (i < 1) throw new Error(t("bench.kv_bad", { s: part }));
    const v = part.slice(i + 1);
    let val = v;
    try { const j = JSON.parse(v); if (j === null || ["number", "boolean"].includes(typeof j)) val = j; } catch (e) { /* text */ }
    out[part.slice(0, i)] = val;
  }
  return out;
}
function renderLaunch() {
  const box = $("#bench-launch"), info = LAUNCH.info, why = $("#bench-launch-why");
  if (LAUNCH.error && LAUNCH.error.status === 404) { box.hidden = true; return; }
  box.hidden = false;
  const avail = !!(info && info.available);
  why.hidden = avail && !(info && info.problem) && info.may_start;
  why.textContent = LAUNCH.error ? errText(LAUNCH.error)
    : !info ? "" : !avail ? t("bench.no_hibench")
    : !info.may_start ? t("bench.not_allowed") : info.problem || "";
  $("#bench-hibench").textContent = avail ? info.hibench : "";
  $("#bench-form").hidden = !avail || !info.may_start;
  $("#btn-bench-suites").hidden = !avail;
  if (!avail) { $("#bench-proc").hidden = true; return; }
  const sel = $("#bench-suite"), keep = sel.value || LAUNCH.suite;
  sel.innerHTML = info.suites.map((s) => `<option value="${esc(s.name)}"${s.checked && !s.python ? " disabled" : ""}>${esc(s.name)}${
    !s.checked ? " · " + esc(t("bench.unchecked")) : !s.python ? " · " + esc(t("bench.no_env")) : ""}</option>`).join("");
  if (keep && info.suites.some((s) => s.name === keep && (!s.checked || s.python))) sel.value = keep;
  suiteNote();
  const run = info.run, going = !!run && run.state !== "ended";
  $("#btn-bench-start").disabled = going || LAUNCH.busy;
  $("#btn-bench-stop").hidden = !going;
  $("#btn-bench-stop").disabled = !going || run.state === "stopping";
  $("#bench-proc").hidden = !run;
  if (!run) { $("#bench-live").hidden = true; return; }
  // The live view follows the run started here: polled while it goes, once more after.
  if (S.page === "bench" && (run.state !== "ended" || !LIVE.info || LIVE.info.run_id !== run.id
      || !["ended", "unavailable"].includes(LIVE.info.status))) startLive();
  $("#bench-proc-title").textContent = `${run.suite} · ${run.policy}`;
  const st = run.state === "ended" ? (run.stopped ? "interrupted" : run.returncode === 0 ? "finished" : "failed") : run.state;
  const stEl = $("#bench-proc-state");
  stEl.className = "bench-st bench-st-" + st;
  stEl.textContent = t("bench.proc." + st, { code: run.returncode });
  const log = $("#bench-log"), atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
  log.textContent = (info.log || []).join("\n");
  if (atEnd) log.scrollTop = log.scrollHeight;
}
function suiteNote() {
  const info = LAUNCH.info, s = info && info.suites.find((x) => x.name === $("#bench-suite").value);
  $("#bench-suite-note").textContent = !s ? "" : !s.checked ? t("bench.unchecked_note")
    : s.ready === false ? t("bench.not_ready_note", { suite: s.name }) : "";
}
$("#bench-suite").addEventListener("change", () => { LAUNCH.suite = $("#bench-suite").value; suiteNote(); });
$("#btn-bench-suites").addEventListener("click", async (e) => {
  e.target.disabled = true;
  await loadLaunch(true);
  e.target.disabled = false;
});
$("#bench-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const num = (id) => ($(id).value === "" ? null : Number($(id).value));
  let body;
  try {
    body = { suite: $("#bench-suite").value, policy: $("#bench-policy").value.trim(),
      tasks: $("#bench-tasks-f").value.trim(), trials: num("#bench-trials"), max_steps: num("#bench-max-steps"),
      options: parseKv($("#bench-options").value), policy_options: parseKv($("#bench-popts").value),
      continue_on_error: $("#bench-coe").checked };
  } catch (err) { toast(err.message, true); return; }
  LAUNCH.busy = true; renderLaunch();
  try {
    const r = await api("/api/bench/launch", { method: "POST", body });
    Object.assign(LAUNCH.info, r);
    BENCH.open = r.run.id; BENCH.run = null;
    toast(t("bench.started_toast"));
  } catch (err) { toast(errText(err), true); }
  LAUNCH.busy = false; renderLaunch();
  setTimeout(() => loadBench(), 800);
});
$("#btn-bench-stop").addEventListener("click", async () => {
  if (!confirm(t("bench.stop_confirm"))) return;
  try { Object.assign(LAUNCH.info, await api("/api/bench/launch/stop", { method: "POST" })); } catch (err) { toast(errText(err), true); }
  renderLaunch();
});
// The live view of the run started here (GET /api/bench/live, from its hiBench monitor socket),
// every LIVE_POLL_MS while the page shows and a run is there. Each camera is an <img> of its
// newest JPEG as the monitor sent it; a new one is asked for only when the last has loaded.
const LIVE = { info: null, timer: null, imgs: new Map() };
const LIVE_POLL_MS = 333;
const LIVE_ST = ["waiting", "connecting", "live", "idle", "down", "full", "ended", "unavailable"];
function startLive() {
  if (!LIVE.timer) LIVE.timer = setInterval(() => { if (S.page === "bench") loadLive(); }, LIVE_POLL_MS);
  loadLive();
}
function stopLive() {
  if (LIVE.timer) { clearInterval(LIVE.timer); LIVE.timer = null; }
}
async function loadLive() {
  try { LIVE.info = await api("/api/bench/live"); } catch (e) { LIVE.info = null; }
  renderLive();
  // Nothing more will come once the run's view has ended; the launch poll wakes it again.
  const st = LIVE.info && LIVE.info.status;
  if (!st || st === "none" || st === "ended" || st === "unavailable") stopLive();
}
const dash = (v) => (v == null || v === "" ? "—" : String(v));
function renderLive() {
  const box = $("#bench-live"), L = LIVE.info;
  box.hidden = !L || !LIVE_ST.includes(L.status);
  if (box.hidden) return;
  const stEl = $("#bench-live-state");
  stEl.className = "bench-st bench-live-" + L.status;
  stEl.textContent = t("bench.live_st." + L.status);
  const run = L.run || {}, ep = L.episode || {}, state = L.state || {}, end = L.run_end;
  const note = L.status === "unavailable" ? t(L.reason === "no_monitor" ? "bench.live_no_monitor" : "bench.live_no_socket")
    : L.status === "idle" ? t("bench.live_idle_note")
    : L.status === "full" ? t("bench.live_full_note")
    : L.status === "down" ? t(L.reason === "line_too_long" ? "bench.live_too_long" : "bench.live_down_note")
    : L.status === "waiting" ? t("bench.live_waiting_note") : "";
  const num = (v) => (Number.isFinite(v) ? String(v) : "—");
  const steps = state.step != null || ep.max_steps != null ? `${num(state.step)} / ${num(ep.max_steps)}` : "—";
  const cards = [
    [t("bench.suite"), dash(run.benchmark)], [t("bench.policy"), dash(run.policy)],
    [t("bench.task_short"), num(ep.task_id)], [t("bench.trial"), num(ep.trial)], [t("bench.seed"), num(ep.seed)],
    [t("bench.live_steps"), steps], [t("bench.live_refused"), num(state.refused)],
  ];
  const cmd = L.command && L.command.accepted === false && L.command.reason
    ? `<div class="bench-live-cmd">${esc(t("bench.live_last_refused", { why: L.command.reason }))}</div>` : "";
  const endText = end ? (end.interrupted ? t("bench.live_run_interrupted")
    : t("bench.live_run_done", { rate: pct(end.macro) })) : "";
  const eps = (L.episodes || []).map((e) => `<tr><td class="num">${num(e.task_id)}</td><td class="num">${num(e.trial)}</td>
    <td>${e.success ? `<b class="ok">${esc(t("bench.success"))}</b>` : esc(t("bench.fail"))}</td>
    <td>${esc(endedText(e.ended))}</td><td class="num">${num(e.steps)}</td>
    <td class="num">${Number.isFinite(e.wall_s) ? e.wall_s.toFixed(1) : "—"}</td></tr>`).join("");
  const body = $("#bench-live-body");
  // Built once per layout so the camera <img>s are kept between polls.
  if (!body.querySelector(".bench-live-cams")) {
    body.innerHTML = `<p class="muted bench-live-note"></p><div class="bench-cards bench-live-cards"></div>
      <div class="bench-live-instr"></div><div class="bench-live-cmdbox"></div><div class="bench-live-cams"></div>
      <div class="bench-live-end"></div><div class="bench-live-eps"></div>`;
    LIVE.imgs.clear();
  }
  const noteEl = body.querySelector(".bench-live-note");
  noteEl.textContent = note; noteEl.hidden = !note;
  body.querySelector(".bench-live-cards").innerHTML = cards.map(([k, v]) =>
    `<div class="bench-card"><span class="muted">${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
  const instr = ep.instruction || state.instruction;
  body.querySelector(".bench-live-instr").innerHTML = instr
    ? `<span class="muted">${esc(t("bench.live_instruction"))}</span> ${esc(instr)}` : "";
  body.querySelector(".bench-live-cmdbox").innerHTML = cmd;
  const endEl = body.querySelector(".bench-live-end");
  endEl.textContent = endText; endEl.hidden = !endText;
  body.querySelector(".bench-live-eps").innerHTML = eps ? `<h3>${esc(t("bench.live_recent"))}</h3>
    <table class="events"><thead><tr><th class="num">${esc(t("bench.task_short"))}</th><th class="num">${esc(t("bench.trial"))}</th>
    <th>${esc(t("bench.result"))}</th><th>${esc(t("bench.ended"))}</th><th class="num">${esc(t("bench.steps"))}</th>
    <th class="num">${esc(t("bench.wall"))}</th></tr></thead><tbody>${eps}</tbody></table>` : "";
  renderLiveCams(body.querySelector(".bench-live-cams"), L.cameras || []);
}
function renderLiveCams(box, cams) {
  const names = new Set(cams.map((c) => c.name));
  for (const [name, el] of LIVE.imgs) if (!names.has(name)) { el.remove(); LIVE.imgs.delete(name); }
  for (const c of cams) {
    let el = LIVE.imgs.get(c.name);
    if (!el) {
      el = document.createElement("figure");
      el.className = "bench-live-cam";
      const img = document.createElement("img");
      img.alt = c.name;
      img.addEventListener("load", () => { img.dataset.busy = ""; });
      img.addEventListener("error", () => { img.dataset.busy = ""; });
      const cap = document.createElement("figcaption");
      cap.textContent = c.name;   // text, not markup
      el.append(img, cap);
      box.append(el);
      LIVE.imgs.set(c.name, el);
    }
    const img = el.querySelector("img");
    if (String(c.n) !== img.dataset.n && !img.dataset.busy) {
      img.dataset.n = String(c.n); img.dataset.busy = "1";
      img.src = `/api/bench/live/frames/${encodeURIComponent(c.name)}?n=${encodeURIComponent(c.n)}`;
    }
  }
}

$("#bench-ended").addEventListener("change", (e) => { BENCH.ended = e.target.value; renderBenchRun(); });
$("#bench-task-on").addEventListener("click", () => { BENCH.task = null; renderBenchRun(); });
$("#btn-bench-reload").addEventListener("click", () => loadBench());

// The visualizer is same-origin: follow hiUI's theme without reloading it.
function themeDataFrame() {
  try {
    const doc = $("#data-frame").contentDocument;
    if (doc && doc.documentElement) doc.documentElement.classList.toggle("dark", window.getTheme() === "dark");
  } catch (e) { /* not loaded yet */ }
}

// ------------------------------------------------------------------ language and theme switches

// Redraw everything built at render time; static markup is refilled by applyI18n.
function onLang() {
  applyI18n(); renderToggles();
  if (S.configs.length) renderConfigs();
  renderBenchCards();
  onSessionText(); onUser(); updateChrome(); updateHealth();
  if (S.wsDown) $("#sb-conn").textContent = "● " + t("sb.reconnecting");
  renderAgent();
  if (S.session) {
    renderOverview(true); updateOverview();
    if (M3.viewer) M3.viewer.label();
    sync3d();  // the 3D view's message, if it shows one
    // Skill cards keep the parameters typed into them: only their texts change.
    if (!S.session.skills.length) renderSkills();
    $$("#skills [data-req]").forEach((el) => (el.textContent = t("skill.requires", { req: el.dataset.req })));
    $$("#skills [data-dur]").forEach((el) => (el.textContent = t("skill.duration", { s: el.dataset.dur })));
    $$("#skills .out").forEach((el) => {
      if (el.dataset.running) el.textContent = t("skill.running");
      else if (skillErr.has(el)) el.textContent = errText(skillErr.get(el));
    });
  }
  if (S.page === "log") updateLog();
  if (S.page === "motion") renderMotion();
  if (S.page === "info") renderMonitor(); else renderAlerts();
  if (S.page === "users" && S.users) renderUsers();
  if (DATA.list || DATA.error) renderDatasets();
  if (BENCH.runs || BENCH.error) renderBench();
  if (LIVE.info) renderLive();
  if (document.body.classList.contains("need-login")) {
    $("#login-submit").textContent = loginTab === "register" ? t("login.register") : t("login.login");
    renderLoginText();
  }
}
// The parts of onSession() that are text, without its side effects (rebuilding joints, history).
function onSessionText() {
  const s = S.session;
  $("#robot-name").textContent = topRobot(s);
  $("#mode-tag").textContent = s ? t("mode." + s.mode) : "";
  const d = $("#btn-disconnect2"); if (d) d.textContent = t("connect.disconnect_short");
  const m = $("#connect-current .mode-tag"); if (m && s) m.textContent = t("mode." + s.mode);
  if (S.selJoint == null) $("#chart-name").textContent = t("jt.pick");
}
window.addEventListener("hiui:lang", onLang);
window.addEventListener("hiui:theme", () => {
  renderToggles(); if (S.page === "joints" || S.page === "overview") drawChart();
  themeDataFrame();
});
onLang();

// ------------------------------------------------------------------ start

async function enter() {
  await loadConfigs();
  const s = await api("/api/session");
  const h = location.hash.slice(1), want = PAGE_ALIAS[h] || h;
  await pollAgent();  // a hiBench episode driven from here opens the overview with no robot
  // "#agent" opens the panel (go sets it); "#overview" closes it.
  if (s.connected) { S.session = s; onSession(); go(h || "overview"); }
  else { onSession(); go(NO_ROBOT_PAGES.includes(want) || (want === "overview" && AG.bench) ? h : "connect"); }
  S.started = true;  // hashchange routes from here on (before, the login page is up)
  connectStream();
}

(async function start() {
  // Old links carried ?token=; logins replaced it, so drop it from the address bar.
  const q = new URLSearchParams(location.search);
  if (q.has("token")) {
    q.delete("token");
    history.replaceState(null, "", location.pathname + (q.size ? "?" + q : "") + location.hash);
  }
  const me = await api("/api/auth/me");
  document.body.classList.toggle("accounts", me.required);
  if (me.required && !me.user) { firstAccount = !!me.first; showLogin(); return; }
  S.user = me.user; onUser();
  await enter();
})();
