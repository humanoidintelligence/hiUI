(function () {
// Force and tactile view: one source on the home stage (and its rail thumbnail), drawn on a
// canvas from readings in the shape of hiRobot's live monitor (hiui/robot/force.py):
//   sensors: [{name, kind: "wrench"|"tactile", shape, units, reference, range, force_range,
//              torque_range, layout: [{name, index, grid, at}], mirror_of, labels}]
//   data:    {wrench: {name: [fx,fy,fz,tx,ty,tz]}, tactile: {name: {sum, max, regions}},
//             tactile_full: {name: {shape, data}}}
// A connected robot gives both through /api/session and /api/stream; a hiBench run through
// /api/bench/live (hello.force_sensors, state). Missing numbers are null.
//
// A classic script (loaded before app.js, as i18n.js is): sets window.HiForce.
//
// What shows is the person's choice (forceSettings), kept in localStorage per robot name:
//   hidden: sensor names not shown; wrench: "arrows" | "plot" | "numbers";
//   tactile: "grid" | "summary"; torque: whether the torque arrow / curves show.

const KEY = "hiui.force.";
const HISTORY = 200;          // samples kept for the curves (about 10 s at 20 Hz)
const DEFAULTS = { hidden: [], wrench: "arrows", tactile: "grid", torque: true };

function forceSettings(robot) {
  let v = {};
  try { v = JSON.parse(localStorage.getItem(KEY + robot) || "{}") || {}; } catch (e) { v = {}; }
  const out = { ...DEFAULTS, ...v };
  if (!["arrows", "plot", "numbers"].includes(out.wrench)) out.wrench = DEFAULTS.wrench;
  if (!["grid", "summary"].includes(out.tactile)) out.tactile = DEFAULTS.tactile;
  if (!Array.isArray(out.hidden)) out.hidden = [];
  out.torque = out.torque !== false;
  return out;
}
function saveForceSettings(robot, v) {
  try { localStorage.setItem(KEY + robot, JSON.stringify(v)); } catch (e) { /* private mode */ }
}

// Colours from the theme; the dark theme's values as fallbacks.
function colors() {
  const cs = getComputedStyle(document.documentElement);
  const v = (n, d) => cs.getPropertyValue(n).trim() || d;
  return { grid: v("--chart-grid", "#2a313b"), text: v("--chart-text", "#8b95a3"),
    fx: v("--force-x", "#e5534b"), fy: v("--force-y", "#57ab5a"), fz: v("--force-z", "#4f8cff"),
    torque: v("--chart-target", "#f0a33a"), empty: v("--panel2", "#1e232b") };
}

// A tactile cell's colour: 0 transparent-ish, the top of the range bright (turbo-like ramp).
function heat(f) {
  const x = Math.min(Math.max(f, 0), 1);
  const stops = [[48, 18, 59], [40, 120, 220], [30, 200, 170], [160, 230, 60], [250, 180, 40], [225, 50, 20]];
  const p = x * (stops.length - 1), i = Math.min(Math.floor(p), stops.length - 2), k = p - i;
  const c = stops[i].map((a, j) => Math.round(a + (stops[i + 1][j] - a) * k));
  return `rgb(${c[0]},${c[1]},${c[2]})`;
}

const fmt = (v, d = 1) => (v == null || !Number.isFinite(v) ? "—" : v.toFixed(d));
const norm = (a, b, c) => Math.hypot(a || 0, b || 0, c || 0);

// One view: a <div> with a canvas; update(sensors, data) redraws. t: the page's translator.
function createForceView(t) {
  const root = document.createElement("div");
  root.className = "force-view";
  const canvas = document.createElement("canvas");
  const empty = document.createElement("div");
  empty.className = "force-empty";
  root.append(canvas, empty);
  const hist = new Map();       // wrench name -> [[fx,fy,fz,tx,ty,tz], ...]
  let robot = "", sensors = [], data = {}, opts = forceSettings("");
  let raf = 0;

  function push(d) {
    for (const [name, w] of Object.entries((d && d.wrench) || {})) {
      if (!hist.has(name)) hist.set(name, []);
      const h = hist.get(name); h.push(w); if (h.length > HISTORY) h.shift();
    }
  }

  function shown() {
    return sensors.filter((s) => !opts.hidden.includes(s.name));
  }

  function draw() {
    raf = 0;
    const W = canvas.clientWidth, H = canvas.clientHeight;
    const list = shown();
    empty.hidden = !!list.length && !!(W && H);
    if (!list.length) {
      empty.textContent = sensors.length ? t("force.all_hidden") : t("force.none");
      return;
    }
    if (!W || !H) return;
    const dpr = window.devicePixelRatio || 1;
    const bw = Math.round(W * dpr), bh = Math.round(H * dpr);
    if (canvas.width !== bw || canvas.height !== bh) { canvas.width = bw; canvas.height = bh; }
    const g = canvas.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    const col = colors();
    const small = W < 260;    // a rail thumbnail: pictures only, no labels
    // One cell per sensor, in a grid as square as the box allows.
    const n = list.length;
    const cols = Math.max(1, Math.round(Math.sqrt(n * W / H)));
    const rows = Math.ceil(n / cols);
    const cw = W / Math.min(cols, n), ch = H / rows;
    list.forEach((s, i) => {
      const x = (i % cols) * cw, y = Math.floor(i / cols) * ch;
      g.save();
      g.beginPath(); g.rect(x, y, cw, ch); g.clip();
      const pad = small ? 4 : 10;
      const box = { x: x + pad, y: y + pad, w: cw - 2 * pad, h: ch - 2 * pad };
      if (!small) {
        g.fillStyle = col.text; g.font = "600 13px sans-serif"; g.textBaseline = "top";
        g.fillText(s.name + (s.units && s.kind === "tactile" ? ` (${s.units})` : ""), box.x, box.y);
        box.y += 20; box.h -= 20;
      }
      if (s.kind === "wrench") drawWrench(g, s, box, col, small);
      else drawTactile(g, s, box, col, small);
      g.restore();
    });
  }

  function drawWrench(g, s, b, col, small) {
    const w = (data.wrench || {})[s.name];
    if (!w) { noData(g, b, col, small); return; }
    const [fx, fy, fz, tx, ty, tz] = w;
    const fr = s.force_range ? Math.max(Math.abs(s.force_range[0]), Math.abs(s.force_range[1])) : null;
    const tr = s.torque_range ? Math.max(Math.abs(s.torque_range[0]), Math.abs(s.torque_range[1])) : null;
    const mode = small && opts.wrench === "numbers" ? "arrows" : opts.wrench;
    const textH = small || mode === "numbers" ? 0 : 34;
    if (mode === "numbers") { wrenchNumbers(g, s, w, b, col); return; }
    const pic = { x: b.x, y: b.y, w: b.w, h: b.h - textH };
    if (mode === "plot") plot(g, hist.get(s.name) || [], pic, col, opts.torque, small);
    else arrows(g, w, pic, col, fr, tr, opts.torque, small, t);
    if (!textH) return;
    g.fillStyle = col.text; g.font = "12px ui-monospace, monospace"; g.textBaseline = "top";
    const F = norm(fx, fy, fz), T = norm(tx, ty, tz);
    g.fillText(`|F| ${fmt(F)} N   fx ${fmt(fx)} fy ${fmt(fy)} fz ${fmt(fz)}`, b.x, b.y + b.h - 32);
    g.fillText(`|τ| ${fmt(T, 2)} N·m   ${t(s.reference === "base" ? "force.ref_base" : "force.ref_sensor")}`,
      b.x, b.y + b.h - 16);
  }

  function wrenchNumbers(g, s, w, b, col) {
    const names = ["fx", "fy", "fz", "tx", "ty", "tz"], units = ["N", "N", "N", "N·m", "N·m", "N·m"];
    g.font = "15px ui-monospace, monospace"; g.textBaseline = "top";
    const lh = Math.min(26, b.h / 7);
    names.forEach((k, i) => {
      g.fillStyle = [col.fx, col.fy, col.fz, col.torque, col.torque, col.torque][i];
      g.fillText(`${k}  ${fmt(w[i], i < 3 ? 2 : 3).padStart(9)} ${units[i]}`, b.x, b.y + i * lh);
    });
    g.fillStyle = col.text; g.font = "12px sans-serif";
    g.fillText(t(s.reference === "base" ? "force.ref_base" : "force.ref_sensor"), b.x, b.y + 6 * lh + 4);
  }

  function drawTactile(g, s, b, col, small) {
    const sum = (data.tactile || {})[s.name];
    const full = (data.tactile_full || {})[s.name];
    if (!sum && !full) { noData(g, b, col, small); return; }
    const wantGrid = opts.tactile === "grid" && full;
    const textH = small ? 0 : (wantGrid ? 18 : 0);
    if (wantGrid) {
      grid(g, s, full, { x: b.x, y: b.y, w: b.w, h: b.h - textH }, col, small, sensors);
    } else {
      summary(g, s, sum, b, col, small, t);
      return;
    }
    if (!textH) return;
    g.fillStyle = col.text; g.font = "12px ui-monospace, monospace"; g.textBaseline = "top";
    g.fillText(`${t("force.sum")} ${fmt(sum && sum.sum, s.units === "raw" ? 0 : 2)}   ${t("force.max")} ${fmt(sum && sum.max, s.units === "raw" ? 0 : 2)}`,
      b.x, b.y + b.h - 15);
  }

  function noData(g, b, col, small) {
    g.fillStyle = col.text; g.font = (small ? "11px" : "13px") + " sans-serif"; g.textBaseline = "top";
    g.fillText(t("force.no_reading"), b.x, b.y + (small ? 0 : 4));
  }

  function schedule() { if (!raf) raf = requestAnimationFrame(draw); }
  new ResizeObserver(schedule).observe(canvas);

  const view = {
    el: root,
    // A new robot (or run): new sensors; keeps the history of sensors that stay.
    setSensors(name, list) {
      if (name !== robot) { hist.clear(); robot = name; opts = forceSettings(name); }
      sensors = Array.isArray(list) ? list : [];
      schedule();
    },
    update(d) { data = d || {}; push(data); schedule(); },
    settings() { return opts; },
    setSettings(v) { opts = v; saveForceSettings(robot, v); schedule(); },
    sensors() { return sensors; },
    redraw: schedule,
  };
  window.HiForce.last = view;   // the newest view (for page scripts and screenshots)
  return view;
}

// Wrench as arrows: force in the x-y plane (top view, x right, y up) and z as a side bar, the
// torque as a ring arc around the centre (its z part) with tx, ty as a small arrow.
function arrows(g, w, b, col, fr, tr, torque, small, t) {
  const [fx, fy, fz, tx, ty, tz] = w.map((v) => v || 0);
  const barW = Math.max(10, Math.min(28, b.w * 0.1));
  const r = Math.max(8, Math.min((b.w - barW - 16) / 2, b.h / 2) - 4);
  const cx = b.x + r + 4, cy = b.y + b.h / 2;
  const F = Math.max(fr || 0, norm(fx, fy, fz), 1);   // the ring is the range (or |F| if over)
  // Rings and axes.
  g.strokeStyle = col.grid; g.lineWidth = 1;
  g.beginPath(); g.arc(cx, cy, r, 0, 2 * Math.PI); g.stroke();
  g.beginPath(); g.arc(cx, cy, r / 2, 0, 2 * Math.PI); g.stroke();
  g.beginPath(); g.moveTo(cx - r, cy); g.lineTo(cx + r, cy); g.moveTo(cx, cy - r); g.lineTo(cx, cy + r); g.stroke();
  if (!small) {
    g.fillStyle = col.text; g.font = "11px sans-serif"; g.textBaseline = "middle";
    g.fillText("x", cx + r + 2, cy); g.fillText("y", cx + 3, cy - r + 6);
    g.textBaseline = "top"; g.fillText(`${F.toFixed(F < 10 ? 1 : 0)} N`, cx + r * 0.72, cy + r * 0.72);
  }
  // Torque about z: an arc, counter-clockwise for positive tz.
  if (torque) {
    const T = Math.max(tr || 0, norm(tx, ty, tz), 0.01);
    const ang = Math.max(-1, Math.min(1, tz / T)) * Math.PI * 1.5;
    if (Math.abs(ang) > 0.02) {
      g.strokeStyle = col.torque; g.lineWidth = small ? 2 : 3;
      g.beginPath(); g.arc(cx, cy, r * 0.85, -Math.PI / 2, -Math.PI / 2 - ang, ang > 0); g.stroke();
    }
    const tl = (norm(tx, ty, 0) / T) * r;
    if (tl > 1) line(g, cx, cy, cx + (tx / norm(tx, ty, 0)) * tl, cy - (ty / norm(tx, ty, 0)) * tl, col.torque, small ? 1.5 : 2, true);
  }
  // Force in the plane.
  const fl = (norm(fx, fy, 0) / F) * r;
  if (fl > 1) line(g, cx, cy, cx + (fx / norm(fx, fy, 0)) * fl, cy - (fy / norm(fx, fy, 0)) * fl, col.fx, small ? 2.5 : 4, true);
  g.fillStyle = col.fx; g.beginPath(); g.arc(cx, cy, small ? 2 : 3, 0, 2 * Math.PI); g.fill();
  // fz: a bar from the middle, up for +z.
  const bx = cx + r + (small ? 8 : 18), top = cy - r, h = 2 * r;
  g.strokeStyle = col.grid; g.lineWidth = 1; g.strokeRect(bx, top, barW, h);
  g.beginPath(); g.moveTo(bx, cy); g.lineTo(bx + barW, cy); g.stroke();
  const zh = Math.max(-1, Math.min(1, fz / F)) * r;
  g.fillStyle = col.fz; g.fillRect(bx + 2, zh > 0 ? cy - zh : cy, barW - 4, Math.abs(zh));
  if (!small) { g.fillStyle = col.text; g.font = "11px sans-serif"; g.textBaseline = "bottom"; g.fillText("z", bx + barW / 2 - 3, top - 2); }
}

function line(g, x0, y0, x1, y1, color, width, head) {
  g.strokeStyle = color; g.fillStyle = color; g.lineWidth = width; g.lineCap = "round";
  g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1, y1); g.stroke();
  if (!head) return;
  const a = Math.atan2(y1 - y0, x1 - x0), L = Math.min(4 + width * 2, Math.hypot(x1 - x0, y1 - y0));
  g.beginPath(); g.moveTo(x1, y1);
  g.lineTo(x1 - L * Math.cos(a - 0.45), y1 - L * Math.sin(a - 0.45));
  g.lineTo(x1 - L * Math.cos(a + 0.45), y1 - L * Math.sin(a + 0.45));
  g.closePath(); g.fill();
}

// Wrench as curves over the last HISTORY samples: fx, fy, fz (and tx, ty, tz dashed, on their
// own scale on the right when shown).
function plot(g, h, b, col, torque, small) {
  g.strokeStyle = col.grid; g.lineWidth = 1;
  for (let k = 0; k <= 4; k++) { const y = b.y + k * b.h / 4; g.beginPath(); g.moveTo(b.x, y); g.lineTo(b.x + b.w, y); g.stroke(); }
  if (!h.length) return;
  const range = (idx) => {
    let m = 0.5;
    for (const w of h) for (const i of idx) if (w[i] != null) m = Math.max(m, Math.abs(w[i]));
    return m * 1.1;
  };
  const fR = range([0, 1, 2]), tR = range([3, 4, 5]);
  const yOf = (v, R) => b.y + b.h / 2 - (v / R) * (b.h / 2);
  const series = (i, color, R, dash) => {
    g.strokeStyle = color; g.lineWidth = small ? 1.2 : 1.8; g.setLineDash(dash); g.beginPath();
    let on = false;
    h.forEach((w, n) => {
      if (w[i] == null) { on = false; return; }
      const x = b.x + (n / (HISTORY - 1)) * b.w;
      on ? g.lineTo(x, yOf(w[i], R)) : g.moveTo(x, yOf(w[i], R)); on = true;
    });
    g.stroke(); g.setLineDash([]);
  };
  if (torque) [3, 4, 5].forEach((i, k) => series(i, [col.fx, col.fy, col.fz][k], tR, [4, 3]));
  [0, 1, 2].forEach((i, k) => series(i, [col.fx, col.fy, col.fz][k], fR, []));
  if (small) return;
  g.fillStyle = col.text; g.font = "11px sans-serif"; g.textBaseline = "top";
  g.fillText(`±${fR.toFixed(fR < 10 ? 1 : 0)} N`, b.x + 2, b.y + 2);
  if (torque) { const s = `±${tR.toFixed(2)} N·m ┄`; g.fillText(s, b.x + b.w - g.measureText(s).width - 2, b.y + 2); }
  const lg = [["fx", col.fx], ["fy", col.fy], ["fz", col.fz]];
  let x = b.x + 2;
  for (const [k, c] of lg) { g.fillStyle = c; g.fillText(k, x, b.y + b.h - 14); x += 22; }
}

// The colour scale of a tactile sensor: its declared range, else 0..the largest value seen
// in this reading (so an idle array still shows its pattern).
function scale(s, data) {
  if (s.range) return s.range;
  let m = 0;
  for (const v of data) if (v != null && v > m) m = v;
  return [0, m || 1];
}

// A tactile array as a heat map. Without a layout: the reading's shape as rows x columns (a flat
// (N,) reading is one row, labelled when the sensor has labels). With a layout: each pad its own
// small grid at its `at` place. mirror_of: drawn with the other sensor's layout, mirrored in x.
function grid(g, s, full, b, col, small, sensors) {
  const [lo, hi] = scale(s, full.data);
  const f = (v) => (v == null ? null : (v - lo) / (hi - lo || 1));
  let layout = s.layout, mirror = false;
  if (!layout && s.mirror_of) {
    const o = sensors.find((x) => x.name === s.mirror_of);
    if (o && o.layout) { layout = o.layout; mirror = true; }
  }
  const shape = full.shape.length ? full.shape : [full.data.length];
  const ncol = shape.length > 1 ? shape.slice(1).reduce((a, c) => a * c, 1) : shape[0];
  const cell = (i, j) => full.data[i * ncol + j];
  const paint = (x, y, w, h, v) => {
    const k = f(v);
    g.fillStyle = k == null ? col.empty : heat(k);
    g.fillRect(x, y, Math.max(w - 1, 1), Math.max(h - 1, 1));
  };
  if (layout) {
    // Pads at their places; each pad's cell size fits the biggest pad in a quarter of the box.
    const side = Math.min(b.w, b.h);
    const ox = b.x + (b.w - side) / 2, oy = b.y + (b.h - side) / 2;
    const maxG = Math.max(...layout.map((r) => Math.max(r.grid[0], r.grid[1])));
    const cs = Math.max(2, (side / 4) / maxG);
    for (const r of layout) {
      const [row, start] = r.index, [gr, gc] = r.grid;
      const ax = mirror ? 1 - r.at[0] : r.at[0];
      const px = ox + ax * side - (gc * cs) / 2, py = oy + r.at[1] * side - (gr * cs) / 2;
      for (let a = 0; a < gr; a++) for (let c = 0; c < gc; c++) {
        const cc = mirror ? gc - 1 - c : c;
        paint(px + c * cs, py + a * cs, cs, cs, cell(row, start + a * gc + cc));
      }
      if (!small) { g.fillStyle = col.text; g.font = "10px sans-serif"; g.textBaseline = "top"; g.fillText(r.name, px, py + gr * cs + 2); }
    }
    return;
  }
  const nrow = shape.length > 1 ? shape[0] : 1;
  const labels = nrow === 1 && s.labels && s.labels.length === ncol && !small ? s.labels : null;
  const lh = labels ? 14 : 0;
  const csz = Math.max(2, Math.min(b.w / ncol, (b.h - lh) / nrow));
  const ox = b.x, oy = b.y;
  for (let i = 0; i < nrow; i++) for (let j = 0; j < ncol; j++) {
    const jj = mirror ? ncol - 1 - j : j;
    paint(ox + j * csz, oy + i * csz, csz, csz, cell(i, jj));
  }
  if (labels) {
    g.fillStyle = col.text; g.font = "10px sans-serif"; g.textBaseline = "top";
    labels.forEach((l, j) => {
      g.save(); g.beginPath(); g.rect(ox + j * csz, oy + csz, csz - 2, lh + 2); g.clip();
      g.fillText(l, ox + j * csz + 1, oy + csz + 2); g.restore();
    });
  }
}

// A tactile sensor's summary: sum and max of the whole array and of each pad, as bars.
function summary(g, s, sum, b, col, small, t) {
  if (!sum) { g.fillStyle = col.text; g.font = "12px sans-serif"; g.textBaseline = "top"; g.fillText(t("force.no_reading"), b.x, b.y); return; }
  const rows = [[t("force.all"), sum]];
  for (const [k, v] of Object.entries(sum.regions || {})) rows.push([k, v]);
  const d = s.units === "raw" ? 0 : 2;
  const hiOf = s.range ? s.range[1] : Math.max(1, ...rows.map(([, v]) => v.max || 0));
  const lh = Math.max(small ? 6 : 16, Math.min(24, b.h / rows.length));
  const lw = small ? 0 : Math.min(110, b.w * 0.35), vw = small ? 0 : 120;
  rows.forEach(([k, v], i) => {
    const y = b.y + i * lh;
    if (y + lh > b.y + b.h + 1) return;
    if (!small) {
      g.fillStyle = col.text; g.font = "12px sans-serif"; g.textBaseline = "middle";
      g.save(); g.beginPath(); g.rect(b.x, y, lw - 4, lh); g.clip(); g.fillText(k, b.x, y + lh / 2); g.restore();
    }
    const bw = Math.max(0, b.w - lw - vw);
    g.fillStyle = col.empty; g.fillRect(b.x + lw, y + 3, bw, lh - 6);
    if (v.max != null) { g.fillStyle = heat(v.max / hiOf); g.fillRect(b.x + lw, y + 3, bw * Math.min(1, v.max / hiOf), lh - 6); }
    if (!small) {
      g.fillStyle = col.text; g.font = "12px ui-monospace, monospace";
      g.fillText(`${t("force.max")} ${fmt(v.max, d)} · Σ ${fmt(v.sum, d)}`, b.x + lw + bw + 6, y + lh / 2);
    }
  });
}

window.HiForce = { createForceView, forceSettings, saveForceSettings, last: null };
})();
