"""Motion controls: the whole-body controllers a robot config can run under.

A config is a *motion control* of a base config B when its own ``defaults:`` names B
alone and its ``layers:`` hold a ``wbc`` layer (hiWBC's ``g1_sonic`` over
``unitree_g1_mujoco_standing``). The picker lists B once; the page switches between
joint control (``"none"``: B itself) and each motion control of B.
"""

from __future__ import annotations

import functools
import logging
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

#: The option id of joint control: the base config, no whole-body controller.
NONE = "none"

#: ``(name, ref)`` of each config the picker lists, in picker order.
Refs = Tuple[Tuple[str, str], ...]


def _raw(ref: str) -> Dict[str, Any]:
    """``ref``'s own YAML, ``defaults:`` not expanded (``{}`` when it does not read)."""
    import yaml
    from hirobot.loading.config import resolve

    try:
        data = yaml.safe_load(resolve(ref).read_text())
    except Exception:  # noqa: BLE001 - a broken config is not a motion control
        return {}
    return data if isinstance(data, dict) else {}


def _file(ref: str, base: Optional[Path] = None) -> Optional[Path]:
    from hirobot.loading.config import resolve

    try:
        return resolve(ref, base=base).resolve()
    except Exception:  # noqa: BLE001 - names nothing
        return None


def _base_and_layer(ref: str, files: Mapping[Path, str]) -> Optional[Tuple[str, Dict[str, Any]]]:
    """``(base name, wbc layer entry)`` when ``ref`` is a motion control of a listed config."""
    data = _raw(ref)
    defaults = data.get("defaults") or []
    if isinstance(defaults, str):
        defaults = [defaults]
    layers = data.get("layers") or []
    wbc = [e for e in layers if isinstance(e, dict) and e.get("type") == "wbc"]
    if len(defaults) != 1 or not isinstance(defaults[0], str) or not wbc:
        return None
    own = _file(ref)
    target = _file(defaults[0], base=own.parent if own else None)
    base = files.get(target) if target is not None else None
    return (base, wbc[0]) if base is not None else None


def _profile_info(profile: str, layer: Mapping[str, Any]) -> Dict[str, Any]:
    """hiWBC's facts on ``profile`` without loading a checkpoint; ``None`` for what is unknown."""
    out: Dict[str, Any] = {"description": "", "joint_names": None, "velocity_limits": None,
                           "locomotion": None, "missing_files": None}
    try:
        import hiwbc
    except ImportError:
        return out
    if hasattr(hiwbc, "profile_info"):   # hiWBC ae0a4aa
        try:
            info = hiwbc.profile_info(profile, dict(layer))
            out.update({k: info.get(k) for k in out})
            return out
        except Exception as e:  # noqa: BLE001 - an unknown profile or variant: description only
            logger.warning("hiwbc.profile_info(%r): %s", profile, e)
    try:
        out["description"] = hiwbc.get_profile(profile).description
    except Exception as e:  # noqa: BLE001 - a broken hiWBC must not break the picker
        logger.warning("hiwbc.get_profile(%r): %s", profile, e)
    return out


def _option(name: str, layer: Mapping[str, Any], base_joints: Optional[List[str]]) -> Dict[str, Any]:
    profile = str(layer.get("profile", ""))
    info = _profile_info(profile, layer)
    # The layer's own joint_names (a config that leaves some joints free) win over the profile's.
    names = layer.get("joint_names") or info.get("joint_names")
    names = None if names is None else [str(n) for n in names]
    free = None
    if names is not None and base_joints is not None:
        free = [j for j in base_joints if j not in names]
    limits = info.get("velocity_limits")
    missing = info.get("missing_files")
    return {
        "id": name, "profile": profile, "description": str(info.get("description") or ""),
        "joint_names": names, "free_joints": free,
        "velocity_limits": None if limits is None else [[float(v) for v in a] for a in limits],
        "missing_files": None if missing is None else [str(f) for f in missing],
        "locomotion": info.get("locomotion"),
    }


def locomotion(ref: str) -> Optional[Dict[str, Any]]:
    """hiWBC's start hints for the ``wbc`` layer in ``ref``'s own YAML (hiWBC 4d46a06's
    ``profile_info()["locomotion"]``: ``start_speed`` per axis, ``turn_in_place``), or
    ``None``: no such layer, not measured, or an older hiWBC."""
    layers = _raw(ref).get("layers") or []
    wbc = [e for e in layers if isinstance(e, dict) and e.get("type") == "wbc"]
    if not wbc:
        return None
    hints = _profile_info(str(wbc[0].get("profile", "")), wbc[0]).get("locomotion")
    return dict(hints) if isinstance(hints, Mapping) else None


def joint_names(ref: str) -> Optional[List[str]]:
    """The joints of ``ref``'s embodiment, ``None`` when it does not load."""
    from hirobot import load_embodiment

    try:
        return list(load_embodiment(ref).joint_names)
    except Exception:  # noqa: BLE001 - the picker reports it
        return None


@functools.lru_cache(maxsize=None)
def motion_index(configs: Refs) -> Dict[str, List[Dict[str, Any]]]:
    """``{base name: [option dicts]}`` over the listed ``configs``, in picker order.

    Every listed config that is not a motion control is a key (an empty list: none).
    Cached per ``configs``: config files do not change while the server runs
    (:func:`clear` empties it).
    """
    files: Dict[Path, str] = {}
    for name, ref in configs:
        f = _file(ref)
        if f is not None:
            files.setdefault(f, name)
    found = {name: _base_and_layer(ref, files) for name, ref in configs}
    # A config that is itself a motion control is not a base (no chains).
    found = {n: v for n, v in found.items() if v is not None and found.get(v[0]) is None}
    refs = dict(configs)
    out: Dict[str, List[Dict[str, Any]]] = {n: [] for n, _ in configs if n not in found}
    for name, (base, layer) in found.items():
        out[base].append(_option(name, layer, joint_names(refs[base])))
    return out


@functools.lru_cache(maxsize=None)
def robot_names(configs: Refs) -> Dict[str, Optional[str]]:
    """Each config's embodiment name (``"unitree-g1"``), ``None`` when it does not load."""
    from hirobot import load_embodiment

    out: Dict[str, Optional[str]] = {}
    for name, ref in configs:
        try:
            out[name] = load_embodiment(ref).name
        except Exception:  # noqa: BLE001 - the picker reports it
            out[name] = None
    return out


def clear() -> None:
    """Forget the cached index (tests that list their own configs)."""
    motion_index.cache_clear()
    robot_names.cache_clear()


def base_of(name: str, index: Mapping[str, List[Dict[str, Any]]]) -> Optional[str]:
    """The base config of ``name``: itself for a base, its base for an option, else ``None``."""
    if name in index:
        return name
    return next((b for b, opts in index.items() if any(o["id"] == name for o in opts)), None)


def active(name: str, index: Mapping[str, List[Dict[str, Any]]]) -> Optional[str]:
    """The option ``name`` runs: its id, ``"none"`` for a base, ``None`` for an unlisted config."""
    if name in index:
        return NONE
    return name if base_of(name, index) is not None else None


def sibling(base: str, index: Mapping[str, List[Dict[str, Any]]],
            robots: Mapping[str, Optional[str]]) -> Optional[str]:
    """For a base with no options: the first other base of the same robot model that has some."""
    robot = robots.get(base)
    if robot is None or index.get(base):
        return None
    return next((b for b, opts in index.items()
                 if b != base and opts and robots.get(b) == robot), None)


def joint_option(base_joints: Optional[List[str]]) -> Dict[str, Any]:
    """The ``"none"`` option: the base config with a slider for every joint."""
    return {"id": NONE, "profile": None,
            "description": "Joint control: no whole-body controller, a slider for every joint",
            "joint_names": None, "free_joints": base_joints, "velocity_limits": None,
            "missing_files": []}
