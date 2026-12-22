"""hiUI's per-config choices, read from ``presets.yaml`` (shipped with the package).

What the robot picker features and in what order, the motion control a featured config
connects with, a robot's icon, the overview panels a config hides (``ui``) and the benchmarks
the picker features. ``HIUI_PRESETS=<file>`` merges a file of the same shape over the shipped
one; the file's own comments say what each key means.
"""

from __future__ import annotations

import copy
import functools
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

#: The shipped file.
PACKAGED = Path(__file__).with_name("presets.yaml")
#: Names a file of one's own, merged over :data:`PACKAGED`.
ENV = "HIUI_PRESETS"

_TOP = ("configs", "featured_ui", "robots", "bench")
_CONFIG_KEYS = ("featured", "default_motion", "ui")
_UI_KEYS = ("hide", "main_camera")


class PresetsError(ValueError):
    """A presets file that does not read or has the wrong shape; the message names the file
    and the key."""


def _str(v: Any, where: str, optional: bool = True) -> Optional[str]:
    if v is None and optional:
        return None
    if not isinstance(v, str) or not v:
        raise PresetsError(f"{where}: a name, not {v!r}")
    return v


def _ui(v: Any, where: str) -> Dict[str, Any]:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise PresetsError(f"{where}: a mapping with {', '.join(_UI_KEYS)}, not {v!r}")
    out: Dict[str, Any] = {}
    for k, x in v.items():
        if k == "hide":
            if not isinstance(x, list):
                raise PresetsError(f"{where}.hide: a list of panel ids, not {x!r}")
            out["hide"] = [_str(i, f"{where}.hide", optional=False) for i in x]
        elif k == "main_camera":
            if x is not None:
                out["main_camera"] = _str(x, f"{where}.main_camera")
        else:
            raise PresetsError(f"{where}: unknown key {k!r} (known: {', '.join(_UI_KEYS)})")
    return out


def _mapping(v: Any, where: str) -> Dict[str, Any]:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise PresetsError(f"{where}: a mapping, not {type(v).__name__}")
    return v


def check(data: Any, src: str) -> Dict[str, Any]:
    """``data`` (one file's YAML) checked and normalized; :class:`PresetsError` if it is not
    a presets file."""
    top = _mapping(data, src)
    for k in top:
        if k not in _TOP:
            raise PresetsError(f"{src}: unknown key {k!r} (known: {', '.join(_TOP)})")
    out: Dict[str, Any] = {"configs": {}, "robots": {}}
    for name, entry in _mapping(top.get("configs"), f"{src}: configs").items():
        where = f"{src}: configs.{name}"
        entry = _mapping(entry, where)
        c: Dict[str, Any] = {}
        for k, v in entry.items():
            if k not in _CONFIG_KEYS:
                raise PresetsError(f"{where}: unknown key {k!r} (known: {', '.join(_CONFIG_KEYS)})")
            c[k] = _ui(v, f"{where}.ui") if k == "ui" else _str(v, f"{where}.{k}")
        out["configs"][str(name)] = c
    if "featured_ui" in top:
        out["featured_ui"] = _ui(top["featured_ui"], f"{src}: featured_ui")
    for rid, entry in _mapping(top.get("robots"), f"{src}: robots").items():
        where = f"{src}: robots.{rid}"
        entry = _mapping(entry, where)
        for k in entry:
            if k != "glyph":
                raise PresetsError(f"{where}: unknown key {k!r} (known: glyph)")
        out["robots"][str(rid)] = {"glyph": _str(entry.get("glyph"), f"{where}.glyph")}
    bench = _mapping(top.get("bench"), f"{src}: bench")
    for k in bench:
        if k != "featured":
            raise PresetsError(f"{src}: bench: unknown key {k!r} (known: featured)")
    if "featured" in bench:
        f = bench["featured"]
        if not isinstance(f, list):
            raise PresetsError(f"{src}: bench.featured: a list of suite names, not {f!r}")
        out["bench"] = {"featured": [_str(s, f"{src}: bench.featured", optional=False)
                                     for s in f]}
    return out


def read(path: Path) -> Dict[str, Any]:
    """One presets file, checked (:func:`check`)."""
    import yaml

    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise PresetsError(f"{path}: cannot read it ({e.strerror or e})") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        at = f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""
        why = getattr(e, "problem", None) or str(e)
        raise PresetsError(f"{path}: not valid YAML{at}: {why}") from None
    return check(data, str(path))


def merge(base: Mapping[str, Any], over: Mapping[str, Any]) -> Dict[str, Any]:
    """``over`` merged over ``base``: a config's or robot's entry key by key (``ui`` too),
    ``featured_ui`` key by key, ``bench.featured`` replaced. A new config goes last."""
    out = copy.deepcopy(dict(base))
    for sect in ("configs", "robots"):
        mine = out.setdefault(sect, {})
        for name, entry in over.get(sect, {}).items():
            cur = dict(mine.get(name, {}))
            for k, v in entry.items():
                cur[k] = {**cur.get("ui", {}), **v} if k == "ui" else v
            mine[name] = cur
    if "featured_ui" in over:
        out["featured_ui"] = {**out.get("featured_ui", {}), **over["featured_ui"]}
    if "bench" in over:
        out["bench"] = {**out.get("bench", {}), **over["bench"]}
    return out


@functools.lru_cache(maxsize=4)
def _load(own: Optional[str], stamp: Any) -> Dict[str, Any]:
    data = read(PACKAGED)
    return merge(data, read(Path(own))) if own else data


def _stamp(path: Optional[str]) -> Any:
    """What changes when ``path`` changes (so an edited file is read again)."""
    try:
        st = os.stat(path) if path else None
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size) if st else None


def load() -> Dict[str, Any]:
    """The presets: the shipped file, with ``$HIUI_PRESETS`` merged over it when set.
    :class:`PresetsError` when a file does not read."""
    own = os.environ.get(ENV) or None
    return copy.deepcopy(_load(own, (_stamp(str(PACKAGED)), _stamp(own))))


def featured_configs(shipped: Iterable[str], p: Optional[Mapping[str, Any]] = None
                     ) -> Dict[str, str]:
    """``{config: category}`` the picker features: per category, the first config with that
    ``featured`` that is in ``shipped`` (so a newer config stands first, an older one in for
    it)."""
    p = load() if p is None else p
    shipped = set(shipped)
    out: Dict[str, str] = {}
    for name, entry in p["configs"].items():
        cat = entry.get("featured")
        if cat and name in shipped and cat not in out.values():
            out[name] = cat
    return out


def featured_order(p: Optional[Mapping[str, Any]] = None) -> List[str]:
    """The configs that have a ``featured`` category, in file order (the picker lists the
    featured ones first, in this order)."""
    p = load() if p is None else p
    return [n for n, e in p["configs"].items() if e.get("featured")]


def default_motion(name: str, p: Optional[Mapping[str, Any]] = None) -> Optional[str]:
    """The motion control ``name`` connects with by default, if the presets name one."""
    p = load() if p is None else p
    return (p["configs"].get(name) or {}).get("default_motion")


def ui(name: str, featured: bool, p: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The ``ui`` of the config ``name``: ``featured_ui`` when it is featured, its own ``ui``
    over that."""
    p = load() if p is None else p
    base = dict(p.get("featured_ui", {})) if featured else {}
    return {**base, **((p["configs"].get(name) or {}).get("ui") or {})}


def glyph(robot: Optional[str], p: Optional[Mapping[str, Any]] = None) -> Optional[str]:
    """The picker card's icon for the robot id ``robot``, if the presets give one."""
    p = load() if p is None else p
    return (p["robots"].get(robot or "") or {}).get("glyph")


def bench_featured(p: Optional[Mapping[str, Any]] = None) -> List[str]:
    """The benchmark section's Featured suites, in order."""
    p = load() if p is None else p
    return list((p.get("bench") or {}).get("featured") or [])
