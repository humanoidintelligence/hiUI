"""Force and tactile readings as JSON for the page, in the shape of hiRobot's live monitor.

Two sources feed the page's force view and both end up in the same shape, the one of hiRobot's
``docs/live.md`` (``hello.force_sensors``, ``state.wrench``, ``state.tactile``,
``state.tactile_full``):

- a robot connected here: :func:`declare` turns ``Embodiment.force_sensors`` into the list
  ``describe()`` gives, :func:`readings` turns an ``Observation`` into the three ``snapshot()``
  fields;
- a hiBench run: :func:`clean_sensors` and :func:`clean_state` check what came from the
  monitor socket (not trusted: names cut short, numbers checked, sizes capped).

NaN and infinite numbers become ``None``. Tactile values are rounded as hiRobot rounds them:
an int for ``raw`` counts, 2 decimals for N and kPa.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np

#: Most sensors kept, longest name, most pads of a layout, most labels.
MAX_SENSORS = 32
MAX_NAME = 64
MAX_REGIONS = 64
MAX_LABELS = 256
#: Most cells of a whole tactile array passed to the page, 20 times a second (larger ones:
#: summary only; Dex3 has 108 a hand).
MAX_CELLS = 1024
#: Fields of a sensor declaration the page reads.
FIELDS = ("name", "kind", "reference", "shape", "units", "range", "force_range",
          "torque_range", "layout", "mirror_of", "labels", "rate_hz")


def _num(v: Any) -> Optional[float]:
    if isinstance(v, (bool, np.bool_)) or not isinstance(v, (int, float, np.integer, np.floating)):
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def _int(v: Any, lo: int = 0, hi: int = 1 << 20) -> Optional[int]:
    if isinstance(v, (bool, np.bool_)) or not isinstance(v, (int, np.integer)):
        return None
    v = int(v)
    return v if lo <= v <= hi else None


def _name(v: Any) -> Optional[str]:
    return v[:MAX_NAME] if isinstance(v, str) and v else None


def _pair(v: Any) -> Optional[List[float]]:
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        return None
    a, b = _num(v[0]), _num(v[1])
    return [a, b] if a is not None and b is not None and a < b else None


def _round(v: Any, units: Optional[str]) -> Optional[float]:
    v = _num(v)
    if v is None:
        return None
    return int(round(v)) if units == "raw" else round(v, 2)


def cells(shape: Sequence[int]) -> int:
    n = 1
    for d in shape:
        n *= d
    return n


# --------------------------------------------------------------- declarations


def clean_sensor(d: Any) -> Optional[Dict[str, Any]]:
    """One sensor declaration (a dict as ``ForceSensor.model_dump(mode="json")`` gives), checked."""
    if not isinstance(d, Mapping):
        return None
    name, kind = _name(d.get("name")), d.get("kind")
    if name is None or kind not in ("wrench", "tactile"):
        return None
    out: Dict[str, Any] = {"name": name, "kind": kind}
    shape = d.get("shape")
    if isinstance(shape, (list, tuple)) and 1 <= len(shape) <= 4:
        dims = [_int(x, 1) for x in shape]
        if all(x is not None for x in dims):
            out["shape"] = dims
    out.setdefault("shape", [6] if kind == "wrench" else [])
    units = d.get("units")
    out["units"] = units if units in ("N", "kPa", "raw") else ("N" if kind == "wrench" else "raw")
    out["reference"] = "base" if d.get("reference") == "base" else "sensor"
    for k in ("range", "force_range", "torque_range"):
        p = _pair(d.get(k))
        if p is not None:
            out[k] = p
    layout = []
    for r in (d.get("layout") or [])[:MAX_REGIONS] if isinstance(d.get("layout"), list) else []:
        if not isinstance(r, Mapping) or _name(r.get("name")) is None:
            continue
        idx, grid, at = r.get("index"), r.get("grid"), r.get("at", (0.5, 0.5))
        if not (isinstance(idx, (list, tuple)) and len(idx) == 3
                and isinstance(grid, (list, tuple)) and len(grid) == 2):
            continue
        idx = [_int(x) for x in idx]
        grid = [_int(x, 1) for x in grid]
        if None in idx or None in grid or idx[2] - idx[1] != grid[0] * grid[1]:
            continue
        at = [_num(x) for x in at] if isinstance(at, (list, tuple)) and len(at) == 2 else [0.5, 0.5]
        at = [0.5 if v is None else min(max(v, 0.0), 1.0) for v in at]
        layout.append({"name": _name(r.get("name")), "index": idx, "grid": grid, "at": at})
    if layout:
        out["layout"] = layout
    if _name(d.get("mirror_of")):
        out["mirror_of"] = _name(d.get("mirror_of"))
    labels = d.get("labels")
    if isinstance(labels, list) and labels and all(isinstance(x, str) for x in labels):
        out["labels"] = [x[:MAX_NAME] for x in labels[:MAX_LABELS]]
    rate = _num(d.get("rate_hz"))
    if rate is not None and rate > 0:
        out["rate_hz"] = rate
    return out


def clean_sensors(v: Any) -> List[Dict[str, Any]]:
    """``hello.force_sensors`` from a monitor socket, checked (bad entries are left out)."""
    if not isinstance(v, list):
        return []
    out, seen = [], set()
    for d in v[:MAX_SENSORS]:
        s = clean_sensor(d)
        if s is not None and s["name"] not in seen:
            seen.add(s["name"])
            out.append(s)
    return out


def declare(sensors: Sequence[Any]) -> List[Dict[str, Any]]:
    """``Embodiment.force_sensors`` as the page's list (the monitor's ``hello`` shape)."""
    dumped = []
    for f in sensors or ():
        try:
            dumped.append(f.model_dump(mode="json"))
        except Exception:  # noqa: BLE001 - not a pydantic model: read its attributes
            dumped.append({k: getattr(f, k, None) for k in FIELDS})
    return clean_sensors(dumped)


# --------------------------------------------------------------- readings


def _summary(arr: np.ndarray, sensor: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """``{sum, max}`` over the cells with a number, ``regions`` per pad of a layout."""
    units = sensor.get("units") if sensor else None

    def pair(v: np.ndarray) -> Dict[str, Any]:
        v = v[np.isfinite(v)]
        return {"sum": _round(v.sum(), units) if v.size else None,
                "max": _round(v.max(), units) if v.size else None}

    out = pair(arr.ravel())
    layout = sensor.get("layout") if sensor else None
    if layout:
        grid = arr.reshape(1, -1) if arr.ndim <= 1 else arr.reshape(arr.shape[0], -1)
        regions = {}
        for r in layout:
            row, start, stop = r["index"]
            ok = row < grid.shape[0] and stop <= grid.shape[1]
            regions[r["name"]] = pair(grid[row, start:stop]) if ok else {"sum": None, "max": None}
        out["regions"] = regions
    return out


def readings(obs: Any, sensors: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """``wrench``, ``tactile`` (summary) and ``tactile_full`` of an ``Observation``.

    ``sensors`` is :func:`declare`'s list. A whole array larger than :data:`MAX_CELLS` is
    left out of ``tactile_full`` (its summary stays).
    """
    declared = {s["name"]: s for s in sensors}
    wrench = {}
    for name, v in (getattr(obs, "wrench", None) or {}).items():
        a = np.asarray(v, dtype=float).ravel()
        wrench[str(name)[:MAX_NAME]] = [_num(x) for x in a[:6]]
    tactile, full = {}, {}
    for name, v in (getattr(obs, "tactile", None) or {}).items():
        name = str(name)[:MAX_NAME]
        try:
            arr = np.asarray(v, dtype=float)
        except (TypeError, ValueError):
            continue
        s = declared.get(name)
        tactile[name] = _summary(arr, s)
        if 0 < arr.size <= MAX_CELLS:
            units = s.get("units") if s else None
            full[name] = {"shape": [int(x) for x in arr.shape] or [1],
                          "data": [_round(x, units) for x in arr.ravel().tolist()]}
    return {"wrench": wrench, "tactile": tactile, "tactile_full": full}


def _clean_minmax(v: Any) -> Dict[str, Any]:
    v = v if isinstance(v, Mapping) else {}
    return {"sum": _num(v.get("sum")), "max": _num(v.get("max"))}


def clean_state(msg: Mapping[str, Any]) -> Dict[str, Any]:
    """``wrench``, ``tactile`` and ``tactile_full`` of a monitor ``state`` message, checked.

    A field the message does not have is left out (``tactile_full`` comes only from a monitor
    opened with ``tactile_full=True``, and not in every state message).
    """
    out: Dict[str, Any] = {}
    w = msg.get("wrench")
    if isinstance(w, Mapping):
        out["wrench"] = {}
        for name, v in list(w.items())[:MAX_SENSORS]:
            if _name(name) and isinstance(v, list) and len(v) == 6:
                out["wrench"][_name(name)] = [_num(x) for x in v]
    tc = msg.get("tactile")
    if isinstance(tc, Mapping):
        out["tactile"] = {}
        for name, v in list(tc.items())[:MAX_SENSORS]:
            if not (_name(name) and isinstance(v, Mapping)):
                continue
            entry = _clean_minmax(v)
            reg = v.get("regions")
            if isinstance(reg, Mapping):
                entry["regions"] = {_name(k): _clean_minmax(r)
                                    for k, r in list(reg.items())[:MAX_REGIONS] if _name(k)}
            out["tactile"][_name(name)] = entry
    tf = msg.get("tactile_full")
    if isinstance(tf, Mapping):
        out["tactile_full"] = {}
        for name, v in list(tf.items())[:MAX_SENSORS]:
            if not (_name(name) and isinstance(v, Mapping)):
                continue
            shape, data = v.get("shape"), v.get("data")
            if not (isinstance(shape, list) and 1 <= len(shape) <= 4 and isinstance(data, list)):
                continue
            dims = [_int(x, 1) for x in shape]
            if None in dims or cells(dims) != len(data) or len(data) > MAX_CELLS:
                continue
            out["tactile_full"][_name(name)] = {"shape": dims, "data": [_num(x) for x in data]}
    return out
