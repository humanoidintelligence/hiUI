(function () {
// The home page's panels: the sources the stage and its rail can show, one entry per kind.
// Each entry gives the tiles it has for a session (`keys`); a robot that lacks what the panel
// needs gets none, so nothing on the page is written per robot model. app.js builds the tiles
// (the 3D canvas, MJPEG streams, the force view and the readings view are moved between stage
// and rail, never rebuilt) and asks this registry which keys to show, in which order.
//
// Panel ids (the same ids as `ui.hide` in presets.yaml and GET /api/session):
//   3d        the robot model
//   camera    one tile per colour camera, key "cam:<name>"
//   depth     one per RGB-D camera, key "depth:<name>", right after its colour tile
//   force     force / tactile sensors (web/force.js)
//   readings  the numbers in Observation.extra (the stream's obs.extra), as values and curves
//
// What shows: everything the robot has, minus the config's defaults (`ui.hide` in
// /api/session), minus what the person hid; the person's choice wins over the defaults. It is
// kept per config in localStorage "hiui.layout.<config>": {hidden: [ids], shown: [ids],
// main: "<tile key>"}. `shown` lists ids the person turned back on against `ui.hide`.
//
// A classic script (loaded before app.js, as force.js is): sets window.HiPanels.

const KEY = "hiui.layout.";
const IDS = ["3d", "camera", "depth", "force", "readings"];
// Camera tiles by camera role (cameras_info[].role, from hiRobot): head, scene, wrist, then the
// rest; cameras without a role keep the order the robot lists them in.
const ROLE_ORDER = ["head", "scene", "wrist"];

function cameraOrder(s) {
  const cams = s.cameras || [];
  const info = Array.isArray(s.cameras_info) ? s.cameras_info : [];
  const role = new Map(info.map((c) => [c && c.name, (c && c.role) || ""]));
  if (![...role.values()].some(Boolean)) return cams.slice();
  const rank = (c) => { const i = ROLE_ORDER.indexOf(role.get(c) || ""); return i < 0 ? ROLE_ORDER.length : i; };
  // A stable sort: same rank, robot order.
  return cams.map((c, i) => [c, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map((x) => x[0]);
}

// ctx: {depth: Set of RGB-D camera names, force: force sensors shown, extra: obs.extra or {}}.
const PANELS = [
  { id: "3d", label: "panel.3d", keys: () => ["3d"] },
  { id: "camera", label: "panel.camera", keys: (s) => cameraOrder(s).map((c) => `cam:${c}`) },
  { id: "depth", label: "panel.depth", keys: (s, ctx) => cameraOrder(s).filter((c) => ctx.depth.has(c)).map((c) => `depth:${c}`) },
  { id: "force", label: "panel.force", keys: (s, ctx) => (ctx.force.length ? ["force"] : []) },
  { id: "readings", label: "panel.readings", keys: (s, ctx) => (numericKeys(ctx.extra).length ? ["readings"] : []) },
];

// The entries of obs.extra the readings panel draws: numbers and arrays of numbers (the server
// already drops images and strings, and arrays over 16 values).
function numericKeys(extra) {
  return Object.keys(extra || {}).filter((k) => {
    const v = extra[k];
    return typeof v === "number" || (Array.isArray(v) && v.length && v.every((x) => x == null || typeof x === "number"));
  }).sort();
}

function load(config) {
  let v = {};
  try { v = JSON.parse(localStorage.getItem(KEY + config) || "{}") || {}; } catch (e) { v = {}; }
  const ids = (x) => (Array.isArray(x) ? x.filter((i) => IDS.includes(i)) : []);
  return { hidden: ids(v.hidden), shown: ids(v.shown), main: typeof v.main === "string" ? v.main : "" };
}
function save(config, v) {
  try { localStorage.setItem(KEY + config, JSON.stringify(v)); } catch (e) { /* private mode */ }
}

// Ids hidden for this config: the person's own choice, else the config's default (ui.hide).
function hiddenIds(config, ui) {
  const own = load(config), def = ((ui && ui.hide) || []).filter((i) => IDS.includes(i));
  return new Set([...def.filter((i) => !own.shown.includes(i)), ...own.hidden]);
}
function setHidden(config, ui, id, hide) {
  const v = load(config), def = ((ui && ui.hide) || []).includes(id);
  v.hidden = v.hidden.filter((i) => i !== id); v.shown = v.shown.filter((i) => i !== id);
  if (hide && !def) v.hidden.push(id);
  if (!hide && def) v.shown.push(id);
  save(config, v);
}
// The tile the stage opens on: the person's pick, else ui.main_camera, else none ("" -> 3d).
function mainKey(config, ui) {
  const own = load(config).main;
  if (own) return own;
  return ui && ui.main_camera ? `cam:${ui.main_camera}` : "";
}
function setMain(config, key) {
  const v = load(config); v.main = key || ""; save(config, v);
}

// {all: [{id, label, keys}] for the panels this robot has, shown: [tile keys] in page order}.
// The 3D panel is never hidden: the stage needs a source to fall back on.
function layout(s, ctx) {
  const config = s.config_name || s.config, hidden = hiddenIds(config, s.ui);
  const all = [], shown = [];
  for (const p of PANELS) {
    const keys = p.keys(s, ctx);
    if (!keys.length) continue;
    all.push({ id: p.id, label: p.label, keys, hidden: p.id !== "3d" && hidden.has(p.id) });
    if (p.id === "3d" || !hidden.has(p.id)) shown.push(...keys);
  }
  // A depth tile goes right after its colour one, when both show.
  const order = [];
  for (const k of shown) {
    if (k.startsWith("depth:") && shown.includes(`cam:${k.slice(6)}`)) continue;
    order.push(k);
    if (k.startsWith("cam:") && shown.includes(`depth:${k.slice(4)}`)) order.push(`depth:${k.slice(4)}`);
  }
  return { all, shown: order };
}

// The readings panel: one row per numeric entry of obs.extra (sorted by key), its value(s) and
// a small curve of the last HISTORY samples (one line per component of an array). A robot's new
// sensor shows here without code for it; the Info page lists the same numbers as text.
const HISTORY = 200;          // about 10 s at the stream's 20 Hz
const LINE = ["--force-x", "--force-y", "--force-z", "--accent"];
function createReadingsView(t) {
  const root = document.createElement("div");
  root.className = "readings-view";
  const list = document.createElement("div");
  list.className = "readings-list";
  const empty = document.createElement("div");
  empty.className = "readings-empty";
  root.append(list, empty);
  const hist = new Map(), rows = new Map();
  let last = {}, raf = 0;

  // U+2212 for minus; a value that rounds to zero shows no sign.
  const fmt = (v) => {
    if (v == null) return "—";
    if (typeof v === "boolean") return String(v);
    const s = Math.abs(v).toFixed(3);
    return (v < 0 && +s !== 0 ? "−" : "") + s;
  };
  function row(k) {
    let r = rows.get(k);
    if (r) return r;
    const e = document.createElement("div"); e.className = "readings-row"; e.dataset.key = k;
    const name = document.createElement("b"); name.textContent = k; name.title = k;
    const val = document.createElement("span"); val.className = "readings-val mono";
    const cv = document.createElement("canvas"); cv.className = "readings-plot";
    e.append(name, val, cv);
    r = { e, val, cv };
    rows.set(k, r);
    return r;
  }
  function update(extra) {
    last = extra || {};
    for (const k of numericKeys(last)) {
      const v = last[k], a = Array.isArray(v) ? v : [v];
      if (!hist.has(k)) hist.set(k, []);
      const h = hist.get(k); h.push(a); if (h.length > HISTORY) h.shift();
    }
    if (!raf && root.isConnected) raf = requestAnimationFrame(draw);
  }
  function draw() {
    raf = 0;
    const keys = numericKeys(last);
    empty.hidden = keys.length > 0;
    empty.textContent = t("panel.readings_none");
    const want = keys.map((k) => row(k).e);
    if (want.length !== list.children.length || want.some((e, i) => list.children[i] !== e)) list.replaceChildren(...want);
    const cs = getComputedStyle(document.documentElement);
    const colors = LINE.map((n) => cs.getPropertyValue(n).trim() || "#4f8cff");
    const grid = cs.getPropertyValue("--chart-grid").trim() || "#2a313b";
    for (const k of keys) {
      const r = row(k), v = last[k];
      r.val.textContent = Array.isArray(v) ? v.map(fmt).join(" ") : fmt(v);
      plot(r.cv, hist.get(k) || [], colors, grid);
    }
  }
  function plot(cv, h, colors, grid) {
    const W = cv.clientWidth, H = cv.clientHeight;
    if (!W || !H) return;
    const dpr = window.devicePixelRatio || 1;
    const bw = Math.round(W * dpr), bh = Math.round(H * dpr);
    if (cv.width !== bw || cv.height !== bh) { cv.width = bw; cv.height = bh; }
    const g = cv.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    let lo = Infinity, hi = -Infinity;
    for (const a of h) for (const x of a) if (typeof x === "number" && isFinite(x)) { lo = Math.min(lo, x); hi = Math.max(hi, x); }
    if (!isFinite(lo)) return;
    if (hi - lo < 1e-9) { lo -= 1; hi += 1; }
    const y = (x) => H - 2 - ((x - lo) / (hi - lo)) * (H - 4);
    if (lo < 0 && hi > 0) {  // the zero line
      g.strokeStyle = grid; g.lineWidth = 1; g.beginPath(); g.moveTo(0, y(0)); g.lineTo(W, y(0)); g.stroke();
    }
    const n = Math.max(...h.map((a) => a.length));
    for (let c = 0; c < n; c++) {
      g.strokeStyle = colors[c % colors.length]; g.lineWidth = 1.4; g.beginPath();
      let pen = false;
      h.forEach((a, i) => {
        const x = a[c];
        if (typeof x !== "number" || !isFinite(x)) { pen = false; return; }
        const px = (i / (HISTORY - 1)) * W;
        if (pen) g.lineTo(px, y(x)); else { g.moveTo(px, y(x)); pen = true; }
      });
      g.stroke();
    }
  }
  // Another robot: forget the last one's curves and rows.
  function reset() { hist.clear(); rows.clear(); last = {}; list.replaceChildren(); }
  return { el: root, update, reset, redraw: () => { if (!raf) raf = requestAnimationFrame(draw); }, keys: () => numericKeys(last) };
}

window.HiPanels = { IDS, PANELS, layout, numericKeys, cameraOrder, hiddenIds, setHidden, mainKey, setMain, load, createReadingsView };
})();
