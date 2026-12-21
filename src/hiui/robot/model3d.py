"""The robot's 3D model for the web view: its model file's visual geoms, meshes and body poses.

hiUI loads the body's model file (the ``model:`` of the robot config's one body, an MJCF
or a URDF, which MuJoCo compiles either way) into a MuJoCo model of its own, used only for
forward kinematics (``mj_kinematics``). It never touches the robot or its simulator: the
joint positions come from the session's latest observation, matched by name the way
hiRobot's MuJoCo driver matches them: the body's ``model.joint_names`` renames applied
first, then ``name`` or ``name_joint``, and a hand joint in its end-effector's
``joint_map`` drives each listed model joint at ``scale * q + offset``. A URDF is read with
its ``<visual>`` shapes kept. Joints the model lacks are skipped; joints with no reading
keep the model's default position. A free joint takes the observed base orientation and
position.

A config with several bodies (two arms) has no one model file: hiUI composes them the way
the simulation world does (:func:`hirobot.sim.world_spec.world_spec`: each body at its
placement, its names prefixed ``left/``), without the simulation's floor or light. Its
joints match the robot's prefixed names. With more than one free joint the observation's
base orientation belongs to no one of them, so each stays at its placed pose.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import struct
import threading
import weakref
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union
from xml.sax.saxutils import quoteattr

import numpy as np

logger = logging.getLogger(__name__)

#: MuJoCo geom types the web view draws (mjtGeom values), by name.
GEOM_TYPES = {0: "plane", 2: "sphere", 3: "capsule", 4: "ellipsoid", 5: "cylinder", 6: "box",
              7: "mesh"}
#: A geom's rgba when the MJCF does not set it; a material's rgba then applies.
DEFAULT_RGBA = (0.5, 0.5, 0.5, 1.0)
#: MuJoCo's viewer hides geom groups from this one up by default (collision geoms, mostly).
HIDDEN_GROUP = 3


#: Longest ``detail`` the UI gets; the log keeps the whole text.
DETAIL_MAX = 200
# A file path (absolute, or from ~): the UI gets its last part only.
_PATH = re.compile(r"(?<![\w.~-])(?:~|\.\.?)?/(?:[^\s'\"/:,;()\[\]{}]+/)*([^\s'\"/:,;()\[\]{}]*)")


def safe_detail(text: str) -> str:
    """``text`` for the browser: file paths cut to their base names, at most ``DETAIL_MAX``."""
    text = _PATH.sub(lambda m: m.group(1), str(text)).strip()
    return text if len(text) <= DETAIL_MAX else text[:DETAIL_MAX - 1] + "…"


class Unavailable:
    """No model for this session; ``reason`` is a short code for the UI and logs.

    ``detail`` is the full text for the log; ``/api/model`` sends ``shown`` when given, else
    :func:`safe_detail` of it.
    """

    def __init__(self, reason: str, detail: str = "", shown: Optional[str] = None) -> None:
        self.reason = reason
        self.detail = detail
        self.shown = shown

    def describe(self) -> Dict[str, Any]:
        shown = self.shown if self.shown is not None else self.detail
        return {"available": False, "reason": self.reason, "detail": safe_detail(shown)}


def _error(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"


#: Model file kinds MuJoCo's ``from_xml_path`` compiles directly, so the web view can draw them.
DRAWABLE_KINDS = ("mjcf", "urdf")


def model_file(config: str) -> Union[str, Unavailable]:
    """The drawable model file of ``config``'s one body (an MJCF or URDF), or why there is none.

    A URDF that points at meshes with ``package://`` needs its ``ref.package_roots`` to resolve
    them; the built-in URDF bodies use relative paths, so that case is not handled yet. Such a
    URDF would reach :class:`Model` and fail there with ``load_failed`` (a missing mesh).
    """
    import hirobot

    try:
        hirobot.load_embodiment(config)
    except Exception as e:  # noqa: BLE001 - a config that loads for make_robot loads here
        return Unavailable("config", _error(e))
    try:
        ref = hirobot.model_path(config)
    except ValueError as e:  # none, or more than one body
        return Unavailable("multi_body", _error(e))
    if ref is None:
        return Unavailable("no_model")
    if ref.kind not in DRAWABLE_KINDS:  # some other model format MuJoCo cannot read here
        return Unavailable("no_model", f"{ref.kind} only")
    path = ref.path
    if not os.path.isfile(path):
        return Unavailable("missing_file", path, shown=os.path.basename(path))
    return path


def load(config: str, joint_names: Sequence[str]) -> Union["Model", Unavailable]:
    """The model of ``config``'s body, or :class:`Unavailable` (never raises)."""
    try:
        import mujoco  # noqa: F401
    except ImportError as e:
        return Unavailable("no_mujoco", _error(e))
    path = model_file(config)
    if isinstance(path, Unavailable) and path.reason == "multi_body":
        return _load_world(config, joint_names, path)
    if isinstance(path, Unavailable):
        return path
    try:
        return Model(_body_spec(config, path).compile(), joint_names, joint_map(config))
    except Exception as e:  # noqa: BLE001 - a missing mesh file, a bad MJCF
        return Unavailable("load_failed", _error(e))


def joint_map(config: Any) -> Dict[str, List[Tuple[str, float, float]]]:
    """Per hand joint with an end-effector ``joint_map``, its model joints ``(name, scale,
    offset)``, as hiRobot's MuJoCo driver drives them (``model_q = scale * q + offset``).

    The names are the embodiment's: prefixed (``left/...``) in a multi-body config, as the
    composed world names them.
    """
    import hirobot

    emb = hirobot.load_embodiment(config)
    return {k: [(e.joint, float(e.scale), float(e.offset)) for e in v]
            for ee in emb.end_effectors for k, v in ee.joint_map.items()}


def _body_spec(config: Any, path: str) -> Any:
    """The ``MjSpec`` of the one body's model file, as the simulation sees it for drawing.

    Its ``model.joint_names`` renames are applied (H1's ``torso_joint`` is the robot's
    ``waist_yaw_joint``), the way hiRobot's driver and ``world_spec`` do. A URDF keeps its
    ``<visual>`` shapes, which MuJoCo's compiler drops by default (it keeps the collision
    shapes, often plain cylinders): see :func:`_urdf_with_visuals`.
    """
    import mujoco

    if path.lower().endswith(".urdf"):
        spec = mujoco.MjSpec.from_string(_urdf_with_visuals(path))
    else:
        spec = mujoco.MjSpec.from_file(path)
    renames = _joint_renames(config)
    if renames:
        from hirobot.sim.sim_world import rename_joints

        rename_joints(mujoco, spec, renames, path)
    return spec


def _joint_renames(config: Any) -> Dict[str, str]:
    """The one body's ``model.joint_names`` (model joint -> robot joint), or none."""
    from hirobot.loading.build import only_body
    from hirobot.loading.tree import load_robot

    _, dev = only_body(load_robot(config), "the 3D view")
    return dict((dev.fields.get("model") or {}).get("joint_names") or {})


def _urdf_with_visuals(path: str) -> str:
    """The URDF's text with a ``<mujoco><compiler discardvisual="false"/>`` extension.

    Setting ``discardvisual`` on an ``MjSpec`` read from the file does not bring the
    visuals back (the URDF reader already dropped them), so it goes in the text. Compiled
    from a string there is no file to resolve relative mesh paths against, so ``meshdir``
    is set to the URDF's directory, which is what MuJoCo uses when it reads the file.
    ``strippath="false"`` keeps the directories in the mesh filenames
    (``../meshes/gr1t2/base_link.STL``): MuJoCo before 4.0 strips them from a URDF by
    default and then looks for every mesh in ``meshdir`` itself.
    A URDF that has its own ``<mujoco>`` element is read unchanged (no visuals).
    """
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if re.search(r"<mujoco\b", text):
        return text
    tag = (f"<mujoco><compiler meshdir={quoteattr(os.path.dirname(os.path.abspath(path)))} "
           'strippath="false" discardvisual="false"/></mujoco>')
    out, n = re.subn(r"(<robot\b[^>]*>)", lambda m: m.group(1) + tag, text, count=1)
    return out if n else text


def _load_world(config: str, joint_names: Sequence[str],
                why: Unavailable) -> Union["Model", Unavailable]:
    """Every body of a multi-body ``config`` in one model, or why not (``why`` when it has
    no bodies or one without a model, as before)."""
    try:
        from hirobot.sim.world_spec import world_spec
    except ImportError:  # a hiRobot without it
        return why
    try:
        spec, _ = world_spec(config)
    except FileNotFoundError as e:
        name = os.path.basename(getattr(e, "filename", None) or "") or ""
        return Unavailable("missing_file", _error(e), shown=name or None)
    except Exception as e:  # noqa: BLE001 - no body, a body without a model, a bad placement
        return Unavailable(why.reason, f"{why.detail}; {_error(e)}")
    try:
        return Model(spec.compile(), joint_names, joint_map(config))
    except Exception as e:  # noqa: BLE001 - a missing mesh file, a bad MJCF
        return Unavailable("load_failed", _error(e))


class Model:
    """A model file (MJCF or URDF) compiled for drawing: visual geoms, meshes, and body poses.

    ``source`` is the file's path, or an already compiled ``mujoco.MjModel`` (several bodies
    composed into one).
    """

    def __init__(self, source: Any, joint_names: Sequence[str],
                 joint_map: Optional[Mapping[str, Sequence[Tuple[str, float, float]]]] = None
                 ) -> None:
        import mujoco

        self._mj = mujoco
        m = self.m = (mujoco.MjModel.from_xml_path(source) if isinstance(source, (str, os.PathLike))
                      else source)
        self._d = mujoco.MjData(m)
        self._lock = threading.Lock()
        self.joint_names = list(joint_names)
        jmap = dict(joint_map or {})
        # One entry per driven model joint (1-DoF ones only): the embodiment joint it follows,
        # its qpos address, and model_q = scale * q + offset. A joint is ``name`` or
        # ``name_joint`` in the model; a hand joint in a ``joint_map`` is its listed joints.
        one_dof = (int(mujoco.mjtJoint.mjJNT_HINGE), int(mujoco.mjtJoint.mjJNT_SLIDE))

        def find(cands: Sequence[str]) -> int:
            for cand in cands:
                jid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, cand)
                if jid >= 0:
                    return int(m.jnt_qposadr[jid]) if int(m.jnt_type[jid]) in one_dof else -1
            return -1

        rows: List[Tuple[int, int, float, float]] = []
        unmatched = []
        for i, name in enumerate(self.joint_names):
            targets = ([((j,), sc, off) for j, sc, off in jmap[name]] if name in jmap
                       else [((name, f"{name}_joint"), 1.0, 0.0)])
            found = [(find(c), sc, off) for c, sc, off in targets]
            rows += [(i, q, float(sc), float(off)) for q, sc, off in found if q >= 0]
            if any(q < 0 for q, _, _ in found):
                unmatched.append(name)
        self._idx = np.array([r[0] for r in rows], dtype=int)
        self._qadr = np.array([r[1] for r in rows], dtype=int)
        self._scale = np.array([r[2] for r in rows], dtype=float)
        self._offset = np.array([r[3] for r in rows], dtype=float)
        #: Embodiment joints the model lacks (a joint_map joint: any of its model joints).
        self.unmatched = unmatched
        free = [j for j in range(m.njnt) if int(m.jnt_type[j]) == int(mujoco.mjtJoint.mjJNT_FREE)]
        #: qpos address of the free joint the base orientation drives: the only one, else none.
        self._fq: Optional[int] = int(m.jnt_qposadr[free[0]]) if len(free) == 1 else None
        self._geoms = self._visual_geoms()
        self.bodies: List[int] = sorted({int(m.geom_bodyid[g]) for g in self._geoms})
        self._meshes: List[bytes] = [self._encode_mesh(i) for i in range(m.nmesh)]
        self._gz: Dict[int, bytes] = {}
        self._desc = self._describe()
        h = hashlib.sha1(json.dumps(self._desc, sort_keys=True).encode())
        for b in self._meshes:
            h.update(b)
        #: Changes whenever the drawing would: mesh URLs carry it so browsers may cache them.
        self.key = h.hexdigest()[:16]

    # ----------------------------------------------------------------- geometry

    def _visual_geoms(self) -> List[int]:
        """Geoms to draw: the visual-only ones (no collisions) when the MJCF marks any.

        Many MJCFs carry each part twice, a visual mesh with ``contype`` and
        ``conaffinity`` 0 and a collision copy; drawing both doubles every part.
        Without visual-only geoms, the groups MuJoCo's viewer shows by default.
        """
        m = self.m
        cand = [g for g in range(m.ngeom)
                if m.geom_bodyid[g] != 0 and int(m.geom_type[g]) in GEOM_TYPES
                and m.geom_rgba[g][3] > 0]
        visual = [g for g in cand if m.geom_contype[g] == 0 and m.geom_conaffinity[g] == 0]
        if visual:
            return visual
        shown = [g for g in cand if m.geom_group[g] < HIDDEN_GROUP]
        return shown or cand

    def _rgba(self, g: int) -> List[float]:
        m = self.m
        rgba = m.geom_rgba[g]
        mat = int(m.geom_matid[g])
        if mat >= 0 and np.allclose(rgba, DEFAULT_RGBA):
            rgba = m.mat_rgba[mat]
        return [round(float(v), 4) for v in rgba]

    def _encode_mesh(self, i: int) -> bytes:
        """``<u4 nvert, <u4 nface``, then ``nvert*3`` float32 and ``nface*3`` uint32, little-endian."""
        m = self.m
        va, vn = int(m.mesh_vertadr[i]), int(m.mesh_vertnum[i])
        fa, fn = int(m.mesh_faceadr[i]), int(m.mesh_facenum[i])
        verts = np.ascontiguousarray(m.mesh_vert[va:va + vn], dtype="<f4")
        faces = np.ascontiguousarray(m.mesh_face[fa:fa + fn], dtype="<u4")
        return struct.pack("<II", vn, fn) + verts.tobytes() + faces.tobytes()

    def _describe(self) -> Dict[str, Any]:
        m = self.m
        slot = {b: k for k, b in enumerate(self.bodies)}
        geoms = []
        for g in self._geoms:
            kind = GEOM_TYPES[int(m.geom_type[g])]
            geoms.append({
                "body": slot[int(m.geom_bodyid[g])], "type": kind,
                "size": [round(float(v), 6) for v in m.geom_size[g]],
                "pos": [round(float(v), 6) for v in m.geom_pos[g]],
                "quat": [round(float(v), 6) for v in m.geom_quat[g]],  # [w, x, y, z]
                "rgba": self._rgba(g),
                "mesh": int(m.geom_dataid[g]) if kind == "mesh" else None,
            })
        return {"available": True,
                "bodies": [m.body(b).name or f"body{b}" for b in self.bodies],
                "geoms": geoms, "meshes": int(m.nmesh)}

    def describe(self) -> Dict[str, Any]:
        """``/api/model``: bodies, the geoms on them (in body frames), the mesh count, the key."""
        return {**self._desc, "key": self.key, "unmatched_joints": self.unmatched}

    def mesh(self, i: int, compressed: bool = False) -> bytes:
        """Mesh ``i`` encoded for the browser (gzip-compressed when ``compressed``)."""
        if not 0 <= i < len(self._meshes):
            raise IndexError(f"no mesh {i}; the model has {len(self._meshes)}")
        if not compressed:
            return self._meshes[i]
        with self._lock:
            if i not in self._gz:
                self._gz[i] = gzip.compress(self._meshes[i], compresslevel=6, mtime=0)
            return self._gz[i]

    # ----------------------------------------------------------------- pose

    def pose(self, joint_pos: Optional[Sequence[Optional[float]]],
             base_orientation: Optional[Sequence[float]] = None,
             base_position: Optional[Sequence[Optional[float]]] = None) -> np.ndarray:
        """Each drawn body's ``[x, y, z, qw, qx, qy, qz]`` in the world, one row per body.

        ``joint_pos`` is in the embodiment's joint order (``None`` / NaN: no reading);
        ``base_orientation`` is ``[x, y, z, w]`` like hiRobot's observation, and
        ``base_position`` the base's ``[x, y, z]`` in the world (a fallen robot lies on the
        floor). Both drive the one free joint; without them it keeps the model's pose.
        """
        m, d, mj = self.m, self._d, self._mj
        with self._lock:
            d.qpos[:] = m.qpos0
            if joint_pos is not None and len(self._idx):
                q = np.array([np.nan if v is None else v for v in joint_pos], dtype=float)
                if len(q) == len(self.joint_names):
                    vals = self._scale * q[self._idx] + self._offset
                    ok = np.isfinite(vals)
                    d.qpos[self._qadr[ok]] = vals[ok]
            if self._fq is not None and base_orientation is not None:
                b = np.asarray(base_orientation, dtype=float)
                n = np.linalg.norm(b)
                if b.shape == (4,) and np.isfinite(n) and n > 0:
                    d.qpos[self._fq + 3:self._fq + 7] = b[[3, 0, 1, 2]] / n  # MuJoCo [w, x, y, z]
            if self._fq is not None and base_position is not None:
                p = np.array([np.nan if v is None else v for v in base_position], dtype=float)
                if p.shape == (3,) and np.all(np.isfinite(p)):
                    d.qpos[self._fq:self._fq + 3] = p
            mj.mj_kinematics(m, d)
            return np.hstack([d.xpos[self.bodies], d.xquat[self.bodies]])

    def pose_qpos(self, qpos: Optional[Sequence[float]]) -> np.ndarray:
        """Each drawn body's pose (as :meth:`pose`) with the model's whole ``qpos`` set to
        ``qpos`` (a benchmark world's joint positions); ``None`` or another length: ``qpos0``."""
        m, d, mj = self.m, self._d, self._mj
        with self._lock:
            d.qpos[:] = m.qpos0
            if qpos is not None and len(qpos) == m.nq:
                q = np.asarray(qpos, dtype=float)
                if np.all(np.isfinite(q)):
                    d.qpos[:] = q
            mj.mj_kinematics(m, d)
            return np.hstack([d.xpos[self.bodies], d.xquat[self.bodies]])


def scene(xml: str) -> Union["Model", Unavailable]:
    """A benchmark episode's whole world (hiBench's monitor ``scene`` event: MJCF with
    absolute asset paths) for drawing, or why not. It is posed by :meth:`Model.pose_qpos`."""
    try:
        import mujoco
    except ImportError as e:
        return Unavailable("no_mujoco", _error(e))
    try:
        return Model(mujoco.MjModel.from_xml_string(xml), [])
    except Exception as e:  # noqa: BLE001 - a missing mesh file, an MJCF this MuJoCo refuses
        return Unavailable("load_failed", _error(e))


def quat_from_rpy(rpy: Optional[Sequence[float]]) -> Optional[List[float]]:
    """``[x, y, z, w]`` of roll, pitch, yaw (rad), the inverse of the session's ``base_rpy``."""
    if rpy is None or any(v is None for v in rpy):
        return None
    r, p, y = (float(v) / 2 for v in rpy)
    cr, sr, cp, sp, cy, sy = np.cos(r), np.sin(r), np.cos(p), np.sin(p), np.cos(y), np.sin(y)
    return [sr * cp * cy - cr * sp * sy, cr * sp * cy + sr * cp * sy,
            cr * cp * sy - sr * sp * cy, cr * cp * cy + sr * sp * sy]


Entry = Union[Model, Unavailable]


class Cache:
    """The model of the current session, built on first use and dropped with the session."""

    def __init__(self, build=load) -> None:
        self._build = build
        self._lock = threading.Lock()
        self._ref: Optional[Tuple[Any, Entry]] = None  # (weakref to the session, its entry)

    def get(self, session: Any) -> Entry:
        with self._lock:
            if self._ref is not None and self._ref[0]() is session:
                return self._ref[1]
            self._ref = None  # let the last session's model go before building the next
            entry = self._build(session.config, session.joint_names)
            if isinstance(entry, Unavailable):  # built once per session, so logged once
                logger.warning("no 3D model for %s (%s): %s", session.config, entry.reason,
                               entry.detail or "-")
            self._ref = (weakref.ref(session), entry)
            return entry

    def drop(self) -> None:
        with self._lock:
            self._ref = None
