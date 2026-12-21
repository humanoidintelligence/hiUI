"""Agent mode: discrete, bounded actions for a model that drives the robot through a page.

A computer-use model acts every few seconds, the robot runs at 50 Hz or more. So the model
never streams commands: it asks for one action ("forward 0.25 m", "gripper close", a skill),
this module runs it to its end on the server (closed loop where the robot reports where it
is), and writes the result as text the model reads on the next screenshot.

- **Groups from capabilities.** :func:`capabilities` builds the action groups from what the
  session reports: ``base`` for a walking robot, ``arm:<ee>`` for an end effector the robot
  takes ``CARTESIAN`` targets for and reports a pose of (an arm under IK, or a hand under a
  whole-body controller), ``gripper:<ee>`` for one with a gripper reading (a hand with ``grasp`` poses
  reports one too), ``skill`` for skills without arguments. A robot shows only its groups.
- **One at a time.** :class:`AgentRunner` runs one action on its own thread; another one
  while it runs is refused (:class:`Busy`, HTTP 409), so a model that clicks twice does not
  stack moves. Every action has an id and a result.
- **Bounded.** Each kind has a cap (:data:`LIMITS`); arguments above it are clipped, and the
  receipt says what was run.
- **Same path as the person's page.** Base moves go through ``Session.set_velocity``, end
  effector moves through ``Session.set_ee_target``, so the gate, the arbiter and the walk
  limits apply as they do for a person. The lease is ``hiui-agent`` (``Priority.CALLER``); a
  person takes over with ``Priority.TAKEOVER`` and the agent does not take it back.
- **Simulation only** in this version: :func:`allowed` refuses a real robot.
- **Audit.** Each finished action is one JSON line under ``HIUI_HOME/agent/``.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np

logger = logging.getLogger(__name__)

#: Lease name of the agent in the robot's audit.
LEASE_NAME = "hiui-agent"

#: Caps per action: metres for a base move, degrees for a turn, metres for an end effector
#: step, seconds for one action (a skill has its own timeout, SKILL_TIMEOUT).
LIMITS = {"move_m": 0.5, "turn_deg": 45.0, "ee_m": 0.05, "ee_deg": 30.0, "seconds": 5.0,
          "joint_rad": round(math.radians(10.0), 4), "joint_m": 0.02,
          "turn_walking_seconds": 10.0}
#: The buttons the page offers (each within LIMITS).
MOVE_STEPS = (0.25, 0.5)
TURN_STEPS = (15.0, 45.0)
EE_STEPS = (0.02, 0.05)
#: One joint button: 5 degrees for a turning joint, 2 cm for a sliding one.
JOINT_STEP_RAD = round(math.radians(5.0), 4)
JOINT_STEP_M = 0.02
#: A joint whose limits span less than this (rad or m) is taken as a sliding joint (a
#: gripper finger, a lift) when the session has no MuJoCo model to give the joint's type
#: (``describe()``'s ``slide``): hiRobot's Joint says no type, and most turning joints span
#: more (not all: Beni's head roll spans 0.1 rad, a Sharpa pinky joint 0.26 rad).
PRISMATIC_SPAN = 0.5
#: A joint move ends this close to its target (rad, m).
JOINT_TOL_RAD = math.radians(0.5)
JOINT_TOL_M = 0.001
#: A joint tracks its target with a steady error (hiRobot's toy body about 2 degrees, MuJoCo
#: position actuators under gravity): once the target is reached, the command aims past the
#: goal by EE_GAIN of the miss each command, at most this far (rad, m), inside the limits.
JOINT_BIAS_RAD = math.radians(5.0)
JOINT_BIAS_M = 0.01
#: Fraction of the robot's walk limit an agent move uses: slow enough to stop on target.
SPEED_FRACTION = 0.5
#: How often a base or end effector move sends its command (s); below VELOCITY_TIMEOUT.
COMMAND_PERIOD = 0.1
#: A base move ends this close to its goal (m, rad).
MOVE_TOL = 0.03
TURN_TOL = math.radians(3.0)
#: An end effector move ends this close to its goal (m), or after STALL_S without getting
#: closer by STALL_STEP once its path has ended.
EE_TOL = 0.005
EE_SPEED = 0.05      # m/s along the straight path
STALL_S = 1.0
STALL_STEP = 0.0005
#: After the path: the share of the remaining miss added to the aim each command, and the
#: most the aim may sit past the goal (m), so a target out of reach is not chased far.
EE_GAIN = 0.5
EE_BIAS_MAX = 0.02
#: Seconds a gripper action waits before it reads the opening back.
GRIPPER_WAIT = 1.0
#: The gripper buttons: open or close by this share of the full stroke (0 closed .. 1 open),
#: ramped at GRIPPER_RATE per second so it opens and closes slowly, stoppable midway.
GRIP_STEPS = (0.1, 0.25)
GRIPPER_RATE = 0.5
#: The end effector turn buttons (degrees about the base frame's x, y, z axes), the turn speed
#: (rad/s along the path) and how close counts as there (rad).
ROT_STEPS = (5.0, 15.0)
EE_ROT_SPEED = math.radians(30.0)
EE_ROT_TOL = math.radians(1.5)
SKILL_TIMEOUT = 120.0
#: Finished actions kept in memory (for GET /api/agent/actions/{id}).
KEEP = 200
#: Strings from the robot (skill names, descriptions) are cut to this many characters.
TEXT_MAX = 80

#: How an action ended.
DONE, REFUSED, STOPPED, TAKEN_OVER, TIMEOUT, ESTOPPED, FAILED = (
    "done", "refused", "stopped", "taken_over", "timeout", "estopped", "failed")


class Busy(Exception):
    """Another agent action is running."""


class Refused(Exception):
    """The action cannot run here (unknown, not this robot's, not allowed)."""


class _Interrupted(Exception):
    def __init__(self, status: str, why: str = "") -> None:
        super().__init__(why or status)
        self.status = status


SIM_ONLY = "agent mode runs only in simulation in this version"
#: A simulated robot that stands free with nothing to balance it (Session.falls_unbalanced).
FALLS = "this robot stands free in the simulation with no balance controller and falls over"


def allowed(session: Any) -> str:
    """Why agent mode cannot run on ``session`` (``""`` when it can), in English (the API's
    ``why``; :func:`refusal` is the same for the page, in its language)."""
    if session.mode != "sim":
        return SIM_ONLY
    falls = getattr(session, "falls_unbalanced", None)
    if callable(falls) and falls():
        alt = getattr(session, "agent_alternative", None)
        if alt:
            how = "hiWBC motion control" if alt[1] == "wbc" else "base fixed in place"
            return f"{FALLS}; use {alt[0]} ({how})"
        return f"{FALLS}; use a version with its base fixed in place"
    return ""


def refusal(session: Any) -> Optional[Dict[str, Any]]:
    """:func:`allowed` as an i18n key and its values, ``None`` when agent mode may run."""
    if session.mode != "sim":
        return {"key": "agent.why.sim_only", "args": {}}
    falls = getattr(session, "falls_unbalanced", None)
    if callable(falls) and falls():
        alt = getattr(session, "agent_alternative", None)
        if alt:
            return {"key": f"agent.why.falls_{alt[1]}", "args": {"config": alt[0]}}
        return {"key": "agent.why.falls", "args": {}}
    return None


def _cut(text: Any) -> str:
    s = str(text or "")
    return s if len(s) <= TEXT_MAX else s[:TEXT_MAX - 1] + "…"


# ---- orientation: quaternions [qx, qy, qz, qw] (hiRobot's ee_poses order)

def quat_mul(a: Any, b: Any) -> List[float]:
    """The product ``a * b`` of two quaternions ``[x, y, z, w]``."""
    ax, ay, az, aw = (float(v) for v in a)
    bx, by, bz, bw = (float(v) for v in b)
    return [aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz]


def quat_axis(axis: Any, angle: float) -> List[float]:
    """The rotation by ``angle`` (rad) about the unit vector ``axis``, as ``[x, y, z, w]``."""
    h = 0.5 * float(angle)
    s = math.sin(h)
    return [float(axis[0]) * s, float(axis[1]) * s, float(axis[2]) * s, math.cos(h)]


def quat_norm(q: Any) -> List[float]:
    n = math.sqrt(sum(float(v) * float(v) for v in q))
    return [0.0, 0.0, 0.0, 1.0] if n == 0 else [float(v) / n for v in q]


def quat_angle(a: Any, b: Any) -> float:
    """The angle (rad, 0 .. pi) between two orientations."""
    d = abs(sum(float(x) * float(y) for x, y in zip(quat_norm(a), quat_norm(b))))
    return 2.0 * math.acos(min(1.0, d))


def rot_vector(r: Any) -> Optional[List[float]]:
    """``r`` as a rotation vector ``[rx, ry, rz]`` (rad, base frame), ``None`` when it is not
    3 finite numbers."""
    try:
        v = [float(x) for x in r]
    except (TypeError, ValueError):
        return None
    if len(v) != 3 or not all(math.isfinite(x) for x in v):
        return None
    return v


def turned(q: Any, r: Any, u: float = 1.0) -> List[float]:
    """Orientation ``q`` turned by the share ``u`` of rotation vector ``r`` (rad) about the
    base frame's axes (a turn in the base frame: applied on the left)."""
    n = math.sqrt(sum(x * x for x in r))
    if n == 0 or u == 0:
        return quat_norm(q)
    return quat_norm(quat_mul(quat_axis([x / n for x in r], n * u), q))


def _axis_ok(limits: Any, axis: int, sign: int) -> bool:
    lo, hi = limits[axis]
    return (hi if sign > 0 else -lo) > 0


def capabilities(session: Any) -> List[Dict[str, Any]]:
    """The action groups ``session``'s robot has, each with its buttons.

    A button is ``{"kind", "args", "label"}``: ``label`` is an i18n key plus its values,
    which the page fills in (``{"key": "agent.btn.forward", "args": {"m": 0.25}}``).
    """
    from hirobot import ControlMode

    desc = session.describe()
    snap = session.snapshot()
    groups: List[Dict[str, Any]] = []
    if desc.get("walking"):
        lim = session.velocity_limits
        buttons = []
        for key, axis, sign in (("forward", 0, 1), ("back", 0, -1), ("left", 1, 1),
                                ("right", 1, -1)):
            if not _axis_ok(lim, axis, sign):
                continue
            dx, dy = (sign, 0) if axis == 0 else (0, sign)
            for m in MOVE_STEPS:
                buttons.append({"kind": "move", "args": {"dx": dx * m, "dy": dy * m},
                                "label": {"key": f"agent.btn.{key}", "args": {"m": m}}})
        for key, sign in (("turn_left", 1), ("turn_right", -1)):
            if not _axis_ok(lim, 2, sign):
                continue
            for d in TURN_STEPS:
                buttons.append({"kind": "turn", "args": {"deg": sign * d},
                                "label": {"key": f"agent.btn.{key}", "args": {"deg": d}}})
        if buttons:
            groups.append({"id": "base", "title": {"key": "agent.group.base", "args": {}},
                           "buttons": buttons})
    modes = set(desc.get("action_modes") or ())
    poses = snap.get("ee_poses") or {}
    # Joint control (mink_ik adds CARTESIAN in agent mode), or a whole-body controller that
    # tracks hand targets (hiWBC's SONIC: CARTESIAN beside BASE_VELOCITY).
    if ControlMode.CARTESIAN.value in modes and (session.joint_control or session.walking):
        for ee in desc.get("end_effectors") or ():
            if ee not in poses or poses[ee] is None:
                continue
            groups.append(arm_group(ee))
    grippers = set(snap.get("gripper") or {})
    for ee in sorted(grippers):
        if not (session.joint_control or session.walking):
            break
        groups.append(gripper_group(ee))
    skills = []
    for s in desc.get("skills") or ():
        params = (s.get("parameters") or s.get("args_schema") or {})
        props = params.get("properties") if isinstance(params, dict) else None
        if props:
            continue   # skills with arguments need a form: not in this version
        skills.append({"kind": "skill", "args": {"name": s.get("name")},
                       "label": {"key": "agent.btn.skill", "args": {"name": _cut(s.get("name"))}}})
    if skills:
        groups.append({"id": "skill", "title": {"key": "agent.group.skill", "args": {}},
                       "buttons": skills})
    groups.extend(_joint_groups(session, desc))
    groups.append({"id": "other", "title": {"key": "agent.group.other", "args": {}},
                   "buttons": [{"kind": "hold", "args": {},
                                "label": {"key": "agent.btn.hold", "args": {}}}]})
    return groups


#: The arm buttons: a move along a base frame axis (``d``, m) and a turn about one
#: (``rot_deg``, degrees; roll about x, pitch about y, yaw about z, right-handed).
EE_MOVES = (("ee_forward", (1, 0, 0)), ("ee_back", (-1, 0, 0)), ("ee_left", (0, 1, 0)),
            ("ee_right", (0, -1, 0)), ("ee_up", (0, 0, 1)), ("ee_down", (0, 0, -1)))
EE_TURNS = (("ee_roll_plus", (1, 0, 0)), ("ee_roll_minus", (-1, 0, 0)),
            ("ee_pitch_plus", (0, 1, 0)), ("ee_pitch_minus", (0, -1, 0)),
            ("ee_yaw_plus", (0, 0, 1)), ("ee_yaw_minus", (0, 0, -1)))


def arm_group(ee: str) -> Dict[str, Any]:
    """``arm:<ee>``: moves (cm) and turns (degrees) of one end effector, base frame."""
    buttons = []
    for key, vec in EE_MOVES:
        for m in EE_STEPS:
            buttons.append({"kind": "ee", "args": {"ee": ee, "d": [v * m for v in vec]},
                            "label": {"key": f"agent.btn.{key}", "args": {"cm": round(m * 100)}}})
    for key, vec in EE_TURNS:
        for deg in ROT_STEPS:
            buttons.append({"kind": "ee", "args": {"ee": ee, "rot_deg": [v * deg for v in vec]},
                            "label": {"key": f"agent.btn.{key}", "args": {"deg": round(deg)}}})
    return {"id": f"arm:{ee}", "title": {"key": "agent.group.arm", "args": {"ee": _cut(ee)}},
            "buttons": buttons}


def gripper_group(ee: str) -> Dict[str, Any]:
    """``gripper:<ee>``: close or open by a share of the stroke, slowly (GRIPPER_RATE)."""
    buttons = []
    for sign, key in ((-1, "grip_close"), (1, "grip_open")):
        for step in (GRIP_STEPS if sign > 0 else GRIP_STEPS[::-1]):
            buttons.append({"kind": "gripper", "args": {"ee": ee, "d": sign * step},
                            "label": {"key": f"agent.btn.{key}", "args": {"pct": round(step * 100)}}})
    return {"id": f"gripper:{ee}",
            "title": {"key": "agent.group.gripper", "args": {"ee": _cut(ee)}},
            "buttons": buttons}


def ee_request(kind: str, args: Dict[str, Any]):
    """An ``ee`` action's arguments, checked and clipped: ``(args as run, clipped)``.

    ``d`` [dx, dy, dz] (m) moves the end effector, ``rot_deg`` [rx, ry, rz] (degrees, a
    rotation vector in the base frame) turns it; one of the two per action."""
    d, r = args.get("d"), args.get("rot_deg")
    if (d is None) == (r is None):
        raise Refused("ee: give d [dx, dy, dz] (m) to move, or rot_deg [rx, ry, rz] "
                      "(degrees, base frame) to turn; one of them")
    ee = args.get("ee")
    if d is not None:
        vec = rot_vector(d)
        if vec is None:
            raise Refused("ee: d must be 3 finite numbers [dx, dy, dz] (m, base frame)")
        n = math.sqrt(sum(x * x for x in vec))
        if n == 0:
            raise Refused("ee: d is 0")
        clipped = n > LIMITS["ee_m"] * (1 + 1e-9)   # 0.05 given as 0.05 is not clipped
        if clipped:
            vec = [x * LIMITS["ee_m"] / n for x in vec]
        return {"ee": ee, "d": [round(x, 4) for x in vec]}, clipped
    vec = rot_vector(r)
    if vec is None:
        raise Refused("ee: rot_deg must be 3 finite numbers [rx, ry, rz] (degrees, base frame)")
    n = math.sqrt(sum(x * x for x in vec))
    if n == 0:
        raise Refused("ee: rot_deg is 0")
    clipped = n > LIMITS["ee_deg"] * (1 + 1e-9)
    if clipped:
        vec = [x * LIMITS["ee_deg"] / n for x in vec]
    return {"ee": ee, "rot_deg": [round(x, 2) for x in vec]}, clipped


def gripper_request(args: Dict[str, Any], now: float):
    """A ``gripper`` action's goal opening (0 closed .. 1 open) from ``now``, the opening it
    starts from: ``d`` (a step, -1 .. 1), ``to`` (an opening) or ``open`` (true: 1, false: 0).
    ``(args as run, clipped)``."""
    given = [k for k in ("d", "to", "open") if args.get(k) is not None]
    if len(given) != 1:
        raise Refused("gripper: give one of d (a step, -1 .. 1: negative closes), to (an "
                      "opening 0 closed .. 1 open) or open (true or false)")
    ee, k = args.get("ee"), given[0]
    if k == "open":
        # The old all-or-nothing form: sent at once, no ramp (a client that asks for it wants
        # the gripper shut now, and on hiBench a ramp spends steps of the episode).
        if not isinstance(args["open"], bool):
            raise Refused("gripper: open must be true or false")
        goal = 1.0 if args["open"] else 0.0
        return {"ee": ee, "from": goal, "to": goal}, False
    else:
        v = args[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise Refused(f"gripper: {k} must be a finite number")
        if k == "d" and v == 0:
            raise Refused("gripper: d is 0")
        want = now + float(v) if k == "d" else float(v)
        goal = min(1.0, max(0.0, want))
        clipped = abs(goal - want) > 1e-9
    return {"ee": ee, "from": round(now, 3), "to": round(goal, 3)}, clipped


def prismatic(limit: Any, slide: Optional[bool] = None) -> bool:
    """Whether a joint slides: ``slide`` when the model says (``describe()``'s joint
    ``slide``), else from its position limits ``limit`` (see :data:`PRISMATIC_SPAN`)."""
    if slide is not None:
        return bool(slide)
    return bool(limit) and None not in limit[:2] and (limit[1] - limit[0]) < PRISMATIC_SPAN


def agent_joints(session: Any, desc: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """The joints an agent may step: ``{"name", "limit", "prismatic"}``, in robot order.

    The ones hiUI gives joint targets to itself: every joint in joint control, only the
    ``direct_joints`` of a walking robot; never a velocity-driven one (a wheel).
    """
    desc = desc if desc is not None else session.describe()
    if session.joint_control:
        free = None
    elif session.walking:
        free = set(session.direct_joints)
    else:
        return []
    wheels = set(session.velocity_joints or ())
    out = []
    for j in desc.get("joints") or ():
        if (free is not None and j["name"] not in free) or j["name"] in wheels:
            continue
        out.append({"name": j["name"], "limit": j.get("limit"),
                    "prismatic": prismatic(j.get("limit"), j.get("slide"))})
    return out


def _joint_groups(session: Any, desc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """``joints`` (one part) or ``joints:<part>`` (an assembly) groups: "+" and "-" per joint.

    Marked ``fold``: the page shows them collapsible (a humanoid has 30 and more joints).
    """
    joints = agent_joints(session, desc)
    if not joints:
        return []
    parts = [k for k in (desc.get("parts") or {}) if k not in ("", "(root)")]
    ees = [e for e in desc.get("end_effectors") or () if e]
    by_part: Dict[str, List[Dict[str, Any]]] = {}
    for j in joints:
        # A joint's part: the longest part path its name starts with ("left/joint1": "left"),
        # else the end effector its name starts with (a G1 finger "left_hand_thumb_0":
        # "left_hand"), so each hand's joints are a group of their own, not one list of both.
        part = max((p for p in parts if j["name"].startswith(p + "/")), key=len, default="")
        if not part:
            part = max((e for e in ees if j["name"].startswith((e + "_", e + "/"))),
                       key=len, default="")
        by_part.setdefault(part, []).append(j)
    groups = []
    for part, js in by_part.items():
        buttons = []
        for j in js:
            slide = j["prismatic"]
            step = JOINT_STEP_M if slide else JOINT_STEP_RAD
            amount = {"cm": round(step * 100)} if slide else {"deg": round(math.degrees(step))}
            short = j["name"][len(part) + 1:] if part else j["name"]
            for sign, key in ((1, "joint_plus"), (-1, "joint_minus")):
                buttons.append({"kind": "joint",
                                "args": {"joint": j["name"], "d": round(sign * step, 4)},
                                "label": {"key": f"agent.btn.{key}" + ("_m" if slide else ""),
                                          "args": {"joint": _cut(short), **amount}}})
        title = ({"key": "agent.group.joints_part", "args": {"part": _cut(part), "n": len(js)}}
                 if part else {"key": "agent.group.joints", "args": {"n": len(js)}})
        groups.append({"id": f"joints:{part}" if part else "joints", "title": title,
                       "buttons": buttons, "fold": True})
    return groups


def _joint_readings(session: Any, snap: Dict[str, Any], desc: Dict[str, Any]) -> Dict[str, Any]:
    q = snap.get("joint_pos") or []
    names = list(session.joint_names)
    out: Dict[str, Any] = {}
    for j in agent_joints(session, desc):
        i = names.index(j["name"])
        v = q[i] if i < len(q) else None
        out[j["name"]] = None if v is None else (
            round(float(v) * 100, 1) if j["prismatic"] else round(math.degrees(float(v)), 1))
    return out


def page_state(session: Any, runner: Optional["AgentRunner"]) -> Dict[str, Any]:
    """What the agent panel shows: who holds the robot, its state, the groups, the last action.

    Text only, short, and read from caches (``snapshot`` / ``status``): never a robot call.
    """
    snap = session.snapshot()
    st = session.status()
    desc = session.describe()
    lease = session.lease
    holder = lease.name if lease is not None and lease.active else None
    why = allowed(session)
    pos = snap.get("base_position")
    yaw = _yaw(snap)
    ee = {k: None if v is None else [round(float(x), 3) for x in v[:3]]
          for k, v in (snap.get("ee_poses") or {}).items()}
    battery = st.get("battery") or {}
    cur = None if runner is None else runner._current
    last = None if runner is None else runner.last
    cams = list(desc.get("cameras_with_frames") or [])
    return {
        "allowed": not why, "why": why,
        # The same reason for the page, in its language ({key, args}); None when allowed.
        "why_text": refusal(session) if why else None,
        "robot": _cut(desc.get("config_name") or desc.get("name")),
        "kind": desc.get("kind"), "simulated": desc.get("simulated"),
        "holder": holder, "agent_control": bool(session.agent_control),
        "lease_note": _cut(session.lease_note),
        "estopped": bool(session.estopped), "fault": _cut(st.get("fault")),
        "error": _cut(snap.get("error")),
        "battery": battery.get("soc"),
        "max_joint_temperature": st.get("max_joint_temperature"),
        "skill_running": bool(st.get("skill_running")),
        "base": None if pos is None or yaw is None else {
            "x": round(float(pos[0]), 2), "y": round(float(pos[1]), 2),
            "yaw_deg": round(math.degrees(yaw))},
        "ee": ee,
        "gripper": {k: round(float(v), 2) for k, v in (snap.get("gripper") or {}).items()},
        "camera": cams[0] if cams else None, "cameras": cams,
        "ik_note": _cut(desc.get("ik_note")) if desc.get("ik_note") else "",
        # Where each joint of the joint groups is: degrees, or cm for a sliding joint.
        "joints": _joint_readings(session, snap, desc) if not why else {},
        "groups": capabilities(session) if not why else [],
        "running": None if cur is None else cur.as_dict(),
        "last": None if last is None else last.as_dict(),
        "limits": dict(LIMITS),
    }


@dataclass
class AgentAction:
    """One action and how it went. ``result`` is what the page shows (an i18n key and its
    values); ``detail`` is the robot's own message (English) when it refused."""

    id: int
    kind: str
    args: Dict[str, Any]
    status: str = "running"
    started: float = field(default_factory=time.time)
    ended: Optional[float] = None
    result: Dict[str, Any] = field(default_factory=dict)
    detail: str = ""
    clipped: bool = False
    progress: float = 0.0
    #: Where the action came from: ``page`` (the agent panel, /api/agent) or ``mcp``.
    via: str = "page"

    def as_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["elapsed"] = round((self.ended or time.time()) - self.started, 2)
        return d


def _yaw(snap: Dict[str, Any]) -> Optional[float]:
    rpy = snap.get("base_rpy")
    return None if not rpy or rpy[2] is None else float(rpy[2])


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


class AgentRunner:
    """Runs agent actions on ``session``, one at a time (see the module docstring).

    ``log_dir`` gets one JSON line per finished action (``None``: no log).
    ``clock`` / ``sleep`` are for tests.
    """

    def __init__(self, session: Any, log_dir: Optional[Path] = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Optional[Callable[[float], None]] = None) -> None:
        self.session = session
        self.log_dir = None if log_dir is None else Path(log_dir)
        self._clock = clock
        self._stop = threading.Event()
        self._sleep = sleep or (lambda s: self._stop.wait(s))
        self._lock = threading.Lock()
        self._next = 1
        self._interrupt_status = ""
        self._current: Optional[AgentAction] = None
        self._thread: Optional[threading.Thread] = None
        self.actions: Dict[int, AgentAction] = {}
        self.last: Optional[AgentAction] = None

    # ------------------------------------------------------------ public

    @property
    def busy(self) -> bool:
        return self._current is not None

    def submit(self, kind: str, args: Optional[Dict[str, Any]] = None,
               via: str = "page") -> AgentAction:
        """Start one action; :class:`Busy` while one runs, :class:`Refused` when it cannot."""
        args = dict(args or {})
        why = allowed(self.session)
        if why:
            raise Refused(why)
        if kind not in ("move", "turn", "ee", "gripper", "joint", "skill", "hold"):
            raise Refused(f"unknown action kind {kind!r}")
        if not self.session.agent_control:
            raise Refused("the agent does not hold the robot (a person took over, or agent "
                          "mode is off); a person must hand it back")
        if self.session.estopped:
            raise Refused("e-stopped: a person must reset the robot")
        run, args, clipped = self._prepare(kind, args)
        with self._lock:
            if self._current is not None:
                raise Busy(f"action #{self._current.id} is still running")
            action = AgentAction(id=self._next, kind=kind, args=args, clipped=clipped,
                                 via=via)
            self._next += 1
            self._current = action
            self._stop.clear()
            self._interrupt_status = ""
        self.actions[action.id] = action
        for old in [k for k in self.actions if k <= action.id - KEEP]:
            del self.actions[old]
        self._thread = threading.Thread(target=self._run, args=(action, run),
                                        name=f"hiui-agent-{action.id}", daemon=True)
        self._thread.start()
        return action

    def stop(self) -> Optional[AgentAction]:
        """Stop the running action (it ends ``stopped``) and hold; the action, if any."""
        cur = self._current
        self._stop.set()
        if cur is not None and self._thread is not None:
            self._thread.join(timeout=3.0)
        else:
            self._hold_quietly()
        return cur

    def interrupt(self, status: str) -> None:
        """End the running action as ``status`` (``estopped``, ``taken_over``), no hold."""
        if self._current is not None:
            self._interrupt_status = status
        self._stop.set()

    def get(self, action_id: int) -> Optional[AgentAction]:
        return self.actions.get(action_id)

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)

    # ------------------------------------------------------------ preparing

    def _prepare(self, kind: str, args: Dict[str, Any]):
        """``(run function, args as run, clipped)``; :class:`Refused` for bad arguments."""
        s = self.session

        def num(name: str, default: float = 0.0) -> float:
            v = args.get(name, default)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise Refused(f"{kind}: {name} must be a finite number")
            return float(v)

        if kind == "move":
            if not s.walking:
                raise Refused("this robot does not walk")
            dx, dy = num("dx"), num("dy")
            dist = math.hypot(dx, dy)
            if dist == 0:
                raise Refused("move: dx and dy are both 0")
            clipped = dist > LIMITS["move_m"]
            if clipped:
                dx, dy = dx * LIMITS["move_m"] / dist, dy * LIMITS["move_m"] / dist
            return self._run_move, {"dx": round(dx, 4), "dy": round(dy, 4)}, clipped
        if kind == "turn":
            if not s.walking:
                raise Refused("this robot does not walk")
            d = num("deg")
            if d == 0:
                raise Refused("turn: deg is 0")
            clipped = abs(d) > LIMITS["turn_deg"]
            d = max(-LIMITS["turn_deg"], min(LIMITS["turn_deg"], d))
            return self._run_turn, {"deg": round(d, 2)}, clipped
        if kind == "ee":
            ee = args.get("ee")
            groups = {g["id"] for g in capabilities(s)}
            if f"arm:{ee}" not in groups:
                raise Refused(f"ee: this robot takes no end effector moves for {ee!r}")
            run_args, clipped = ee_request(kind, args)
            return self._run_ee, run_args, clipped
        if kind == "gripper":
            ee = args.get("ee")
            if f"gripper:{ee}" not in {g["id"] for g in capabilities(s)}:
                raise Refused(f"gripper: this robot has no gripper {ee!r} the agent may use")
            now = (s.snapshot().get("gripper") or {}).get(ee)
            now = s.gripper_command(ee, now) if hasattr(s, "gripper_command") else now
            run_args, clipped = gripper_request(args, 0.0 if now is None else float(now))
            return self._run_gripper, run_args, clipped
        if kind == "joint":
            name = args.get("joint")
            js = {j["name"]: j for j in agent_joints(s)}
            if name not in js:
                raise Refused(f"joint: {name!r} is not a joint the agent may move on this robot")
            d = num("d")
            if d == 0:
                raise Refused("joint: d is 0")
            cap = LIMITS["joint_m"] if js[name]["prismatic"] else LIMITS["joint_rad"]
            clipped = abs(d) > cap
            d = max(-cap, min(cap, d))
            return self._run_joint, {"joint": name, "d": round(d, 4)}, clipped
        if kind == "skill":
            name = args.get("name")
            names = [b["args"]["name"] for g in capabilities(s) if g["id"] == "skill"
                     for b in g["buttons"]]
            if name not in names:
                raise Refused(f"skill: {name!r} is not one of this robot's skills without "
                              f"arguments ({', '.join(map(str, names)) or 'none'})")
            return self._run_skill, {"name": name}, False
        return self._run_hold, {}, False

    # ------------------------------------------------------------ running

    def _run(self, action: AgentAction, run: Callable[[AgentAction], None]) -> None:
        try:
            run(action)
            if action.status == "running":
                action.status = DONE
        except _Interrupted as e:
            # Ended early: stopped (a person or the model pressed Stop), e-stopped, or taken
            # over. `progress` says how far into it (s).
            action.status = e.status
            action.result = {"key": f"agent.res.{e.status}", "args": {}}
            if e.status == STOPPED:
                self._hold_quietly()
        except Exception as e:  # noqa: BLE001 - the robot refused: say what it said
            from hirobot import PreemptedError

            if isinstance(e, PreemptedError) or not self.session.agent_control:
                action.status = TAKEN_OVER
                action.result = {"key": "agent.res.taken_over", "args": {}}
            elif self.session.estopped:
                action.status = ESTOPPED
                action.result = {"key": "agent.res.estopped", "args": {}}
            else:
                action.status = REFUSED
                action.detail = _cut(f"{type(e).__name__}: {e}") if len(str(e)) < 400 \
                    else f"{type(e).__name__}: {str(e)[:390]}…"
                action.result = {"key": "agent.res.refused", "args": {}}
                self._hold_quietly()
        finally:
            action.ended = time.time()
            if action.status == "running":
                action.status = FAILED
            with self._lock:
                self._current = None
                self.last = action
            self._write_log(action)

    def _check(self) -> None:
        """Raise :class:`_Interrupted` when the action must end now."""
        s = self.session
        if self._interrupt_status:
            raise _Interrupted(self._interrupt_status)
        if s.estopped:
            raise _Interrupted(ESTOPPED)
        if not s.agent_control:
            raise _Interrupted(TAKEN_OVER)
        if self._stop.is_set():
            raise _Interrupted(STOPPED)

    def _hold_quietly(self) -> None:
        s = self.session
        if s.agent_control and not s.estopped:
            try:
                s.hold()
            except Exception:  # noqa: BLE001 - the action result says what happened
                logger.debug("hold after an agent action failed", exc_info=True)

    def _hints(self) -> Dict[str, Any]:
        """hiWBC's start hints for this robot (``Session.locomotion``), ``{}`` when unknown."""
        hints = getattr(self.session, "locomotion", None)
        return hints if isinstance(hints, dict) else {}

    def _start_speeds(self) -> np.ndarray:
        """Per axis (vx, vy, wz), the least ``|command|`` that starts the robot from standstill:
        the near end of a range that excludes 0 (PM01's vx ``(0.4, 0.8)``) or hiWBC's measured
        ``start_speed`` (rp1's vx 0.3), whichever is larger; 0 when neither is known."""
        start = self._hints().get("start_speed") or {}
        out = []
        for axis, (lo, hi) in zip(("vx", "vy", "wz"), self.session.velocity_limits):
            slowest = min(abs(lo), abs(hi)) if lo * hi > 0 else 0.0
            out.append(max(slowest, float(start.get(axis) or 0.0)))
        return np.array(out)

    def _speeds(self) -> np.ndarray:
        """Per-axis speed (vx, vy, wz) an agent move uses: SPEED_FRACTION of the robot's
        limit in the direction of travel (the larger side of each range), no less than what
        starts it (:meth:`_start_speeds`), and never above the limit."""
        out = []
        for (lo, hi), least in zip(self.session.velocity_limits, self._start_speeds()):
            fast = max(abs(lo), abs(hi))
            out.append(min(fast, max(fast * SPEED_FRACTION, least)))
        return np.array(out)

    def _walk_to_turn(self) -> float:
        """Forward speed to add to a turn, 0 to turn on the spot: hiWBC says this robot does
        not turn in place (PM01, T800), and it walks forward. The slowest that starts it."""
        if self._hints().get("turn_in_place") is not False:
            return 0.0
        lo, hi = self.session.velocity_limits[0]
        if hi <= 0:
            return 0.0
        return float(min(hi, max(self._start_speeds()[0], hi * SPEED_FRACTION * 0.5)))

    def _run_move(self, a: AgentAction) -> None:
        self._base_move(a, np.array([a.args["dx"], a.args["dy"]]), None)

    def _run_turn(self, a: AgentAction) -> None:
        self._base_move(a, None, math.radians(a.args["deg"]))

    def _base_move(self, a: AgentAction, d: Optional[np.ndarray], turn: Optional[float]) -> None:
        """Walk ``d`` (m, body frame at the start) or turn ``turn`` (rad); closed loop on
        ``base_position`` / yaw when the robot reports them, else timed (open loop)."""
        s = self.session
        speeds = self._speeds()
        snap = s.snapshot()
        pos0 = snap.get("base_position")
        yaw0 = _yaw(snap)
        closed = pos0 is not None and yaw0 is not None and None not in pos0[:2]
        if turn is not None:
            goal = abs(turn)
            walk = self._walk_to_turn()
            v = np.array([walk, 0.0, math.copysign(speeds[2], turn)])
            duration = goal / max(speeds[2], 1e-6)
        else:
            dist = float(np.linalg.norm(d))
            unit = d / dist
            v = np.array([unit[0] * speeds[0], unit[1] * speeds[1], 0.0])
            along = float(np.hypot(v[0], v[1]))
            duration = dist / max(along, 1e-6)
            goal = dist
        seconds = LIMITS["seconds"]
        if turn is not None and v[0] > 0:
            # It turns only while walking (hiWBC: PM01, T800), and slowly: 45 degrees took
            # T800 more than 5 s in hiRobot's MuJoCo, so a walking turn gets longer.
            seconds = LIMITS["turn_walking_seconds"]
        cap = seconds if closed else min(seconds, duration)
        t0 = self._clock()
        done = 0.0
        try:
            while True:
                self._check()
                now = self._clock() - t0
                snap = s.snapshot()
                if closed:
                    if turn is not None:
                        y = _yaw(snap)
                        done = abs(_wrap((y if y is not None else yaw0) - yaw0))
                    else:
                        p = snap.get("base_position") or pos0
                        c, sn = math.cos(yaw0), math.sin(yaw0)
                        wx, wy = p[0] - pos0[0], p[1] - pos0[1]
                        # Progress along the asked direction, in the start body frame.
                        bx, by = c * wx + sn * wy, -sn * wx + c * wy
                        done = float(bx * unit[0] + by * unit[1])
                    tol = TURN_TOL if turn is not None else MOVE_TOL
                    if done >= goal - tol:
                        break
                else:
                    done = goal * min(1.0, now / duration) if duration > 0 else goal
                    if now >= duration:
                        break
                a.progress = round(now, 2)
                if now >= cap:
                    if closed:
                        raise _Interrupted(TIMEOUT)
                    break
                s.set_velocity(v.tolist())
                self._sleep(COMMAND_PERIOD)
        except _Interrupted as e:
            self._stand()
            if e.status != TIMEOUT:
                raise
            a.status = TIMEOUT
            self._report_base(a, turn, done, closed, key_prefix="agent.res.timeout_")
            return
        self._stand()
        self._report_base(a, turn, done, closed)

    def _stand(self) -> None:
        s = self.session
        if s.agent_control and not s.estopped:
            try:
                s.set_velocity([0.0, 0.0, 0.0])   # all zeros: stand at once
            except Exception:  # noqa: BLE001
                logger.debug("standing after an agent move failed", exc_info=True)

    def _report_base(self, a: AgentAction, turn: Optional[float], done: float, closed: bool,
                     key_prefix: str = "agent.res.") -> None:
        """The result of a base move: ``<prefix>turned|moved`` (closed loop, measured) or
        ``..._open`` (timed, no odometry), with how far it got and how long it took."""
        elapsed = round(time.time() - a.started, 1)
        if turn is not None:
            key = key_prefix + ("turned" if closed else "turned_open")
            in_place = self._hints().get("turn_in_place")
            if in_place is False and self._walk_to_turn() > 0:
                key += "_walking"      # it walked forward while turning (no turn in place)
            elif in_place is None and key_prefix.endswith("timeout_") and closed:
                key += "_untested"     # nobody measured whether it turns on the spot
            a.result = {"key": key, "args": {"deg": round(math.degrees(done), 1), "s": elapsed}}
        else:
            key = key_prefix + ("moved" if closed else "moved_open")
            a.result = {"key": key, "args": {"m": round(done, 2), "s": elapsed}}

    def _run_ee_turn(self, a: AgentAction) -> None:
        """Turn end effector ``ee`` by ``rot_deg`` (a rotation vector, degrees, base frame)
        about its own point, the position kept: along a path at EE_ROT_SPEED, until within
        EE_ROT_TOL, stalled (STALL_S without getting closer) or ``LIMITS["seconds"]``."""
        s = self.session
        ee = a.args["ee"]
        start = np.asarray(s.snapshot()["ee_poses"][ee], dtype=float)
        r = [math.radians(float(x)) for x in a.args["rot_deg"]]
        goal_q = turned(start[3:], r)
        # A whole-body controller may track another point than the measured one (see
        # Session.ee_command_pose): turn that point about the measured link, so the link turns
        # in place.
        cmd0 = s.ee_command_pose(ee) if hasattr(s, "ee_command_pose") else None
        cmd0 = start.copy() if cmd0 is None else np.asarray(cmd0, dtype=float)
        lever = cmd0[:3] - start[:3]
        total = math.sqrt(sum(x * x for x in r))
        path_t = total / EE_ROT_SPEED
        t0 = self._clock()
        err = quat_angle(start[3:], goal_q)
        best, best_at = err, t0
        here_q = list(start[3:])
        bias = np.zeros(3)

        def deg() -> Dict[str, float]:
            return {"turned_deg": round(math.degrees(quat_angle(start[3:], here_q)), 1),
                    "residual_deg": round(math.degrees(err), 1)}
        try:
            while True:
                self._check()
                now = self._clock()
                pose = (s.snapshot().get("ee_poses") or {}).get(ee)
                miss = None
                if pose is not None and None not in pose[:7]:
                    here_q = list(pose[3:7])
                    err = quat_angle(here_q, goal_q)
                    miss = start[:3] - np.asarray(pose[:3], dtype=float)
                if err <= EE_ROT_TOL and (miss is None or float(np.linalg.norm(miss)) <= EE_TOL / 2):
                    break
                # The position stays where it was: aim past it by the measured sag, as a move
                # does after its path (see _run_ee).
                if miss is not None and now - t0 >= path_t:
                    bias = bias + EE_GAIN * miss
                    n = float(np.linalg.norm(bias))
                    if n > EE_BIAS_MAX:
                        bias *= EE_BIAS_MAX / n
                el = now - t0
                a.progress = round(el, 2)
                if el >= LIMITS["seconds"]:
                    raise _Interrupted(TIMEOUT)
                if el < path_t or err < best - math.radians(0.1):
                    best, best_at = min(best, err), now
                elif now - best_at >= STALL_S:
                    a.result = {"key": "agent.res.ee_turn_stalled", "args": deg()}
                    s.clear_ee_target()
                    return
                u = 1.0 if path_t <= 0 else min(1.0, (el + COMMAND_PERIOD) / path_t)
                q = turned(cmd0[3:], r, u)
                rel = turned(start[3:], r, u)
                # The turn so far as a rotation (q_now * q_start^-1) applied to the lever.
                inv = [-start[3], -start[4], -start[5], start[6]]
                dq = quat_mul(rel, inv)
                lv = quat_mul(quat_mul(dq, [*lever, 0.0]), [-dq[0], -dq[1], -dq[2], dq[3]])[:3]
                target = [*(start[:3] + np.asarray(lv) + bias), *q]
                s.set_ee_target(ee, [float(x) for x in target])
                self._sleep(COMMAND_PERIOD)
        except _Interrupted as e:
            s.clear_ee_target()
            if e.status != TIMEOUT:
                raise
            a.status = TIMEOUT
            a.result = {"key": "agent.res.timeout_ee_turn", "args": deg()}
            return
        s.clear_ee_target()
        a.result = {"key": "agent.res.ee_turned", "args": deg()}

    def _run_ee(self, a: AgentAction) -> None:
        if "rot_deg" in a.args:
            return self._run_ee_turn(a)
        s = self.session
        ee = a.args["ee"]
        start = np.asarray(s.snapshot()["ee_poses"][ee], dtype=float)
        goal = start.copy()
        step = np.asarray(a.args["d"], dtype=float)
        goal[:3] += step
        # Commands go in the frame the robot takes them in; a whole-body controller's may
        # sit off the measured pose (Session.ee_command_pose). The step and the bias are the
        # same in both: one rigid offset on the same link, the orientation kept.
        cmd0 = s.ee_command_pose(ee) if hasattr(s, "ee_command_pose") else None
        cmd0 = start if cmd0 is None else cmd0
        dist = float(np.linalg.norm(goal[:3] - start[:3]))
        path_t = dist / EE_SPEED
        t0 = self._clock()
        best, best_at, err = float("inf"), t0, dist
        here = start[:3].copy()   # the newest measured position

        def mm() -> Dict[str, float]:
            # How far it went and how far from the goal it is (a lone "mm" reads as moved).
            return {"moved_mm": round(float(np.linalg.norm(here - start[:3])) * 1000, 1),
                    "residual_mm": round(err * 1000, 1)}
        # The arm's joints track their targets with a steady error (in MuJoCo the position
        # actuators have no gravity compensation: the UR5e sags about 9 mm under the IK's
        # pose). Once the path is done, aim past the goal by the measured error.
        bias = np.zeros(3)
        try:
            while True:
                self._check()
                now = self._clock()
                pose = (s.snapshot().get("ee_poses") or {}).get(ee)
                miss = None
                if pose is not None and None not in pose[:3]:
                    here = np.asarray(pose[:3], dtype=float)
                    miss = goal[:3] - here
                    err = float(np.linalg.norm(miss))
                if err <= EE_TOL:
                    break
                if miss is not None and now - t0 >= path_t:
                    bias = bias + EE_GAIN * miss
                    n = float(np.linalg.norm(bias))
                    if n > EE_BIAS_MAX:
                        bias *= EE_BIAS_MAX / n
                el = now - t0
                a.progress = round(el, 2)
                if el >= LIMITS["seconds"]:
                    raise _Interrupted(TIMEOUT)
                if el < path_t or err < best - STALL_STEP:
                    best, best_at = min(best, err), now
                elif now - best_at >= STALL_S:
                    # Not a refusal: the IK got as close as it could (a limit, the posture
                    # pulling back). Done, with how far off it stopped.
                    a.result = {"key": "agent.res.ee_stalled", "args": mm()}
                    s.clear_ee_target()
                    return
                u = 1.0 if path_t <= 0 else min(1.0, (el + COMMAND_PERIOD) / path_t)
                target = cmd0.copy()
                target[:3] = cmd0[:3] + u * step + bias
                s.set_ee_target(ee, target.tolist())
                self._sleep(COMMAND_PERIOD)
        except _Interrupted as e:
            s.clear_ee_target()
            if e.status != TIMEOUT:
                raise
            a.status = TIMEOUT
            a.result = {"key": "agent.res.timeout_ee", "args": mm()}
            return
        s.clear_ee_target()
        a.result = {"key": "agent.res.ee_done", "args": mm()}

    def _run_joint(self, a: AgentAction) -> None:
        """Step one joint by ``d`` (rad or m) from where it is, kept inside its limits.

        Through ``Session.set_targets``, the path of the person's slider (``max_speed``, the
        arbiter, the e-stop). Ends within the tolerance, or after STALL_S without getting
        closer (a position actuator's steady error under gravity), or ``timeout`` after
        ``LIMITS["seconds"]``. The result gives where the joint is, in degrees or cm.
        """
        s = self.session
        name, d = a.args["joint"], float(a.args["d"])
        j = next(x for x in agent_joints(s) if x["name"] == name)
        slide = j["prismatic"]
        idx = s.joint_names.index(name)

        def now_pos() -> Optional[float]:
            q = s.snapshot().get("joint_pos") or []
            return None if idx >= len(q) or q[idx] is None else float(q[idx])

        start = now_pos()
        if start is None:
            raise RuntimeError(f"no position reading for joint {name}")
        goal = start + d
        lim = j["limit"]
        at_limit = False
        if lim and None not in lim[:2]:
            kept = min(max(goal, float(lim[0])), float(lim[1]))
            at_limit, goal = kept != goal, kept
        tol = JOINT_TOL_M if slide else JOINT_TOL_RAD
        bias_max = JOINT_BIAS_M if slide else JOINT_BIAS_RAD
        lo, hi = ((float(lim[0]), float(lim[1])) if lim and None not in lim[:2]
                  else (-math.inf, math.inf))
        # How long the rate limit (Session.max_speed) needs to bring the target there.
        path_t = abs(goal - start) / max(float(getattr(s, "max_speed", 0) or 0), 1e-6)
        s.set_targets({name: goal})
        t0 = self._clock()
        best, best_at, err, pos = float("inf"), t0, abs(goal - start), start
        bias = 0.0
        status_key = "agent.res.joint"
        try:
            while True:
                self._check()
                now = self._clock()
                p = now_pos()
                if p is not None:
                    pos, err = p, abs(goal - p)
                if err <= tol:
                    break
                el = now - t0
                a.progress = round(el, 2)
                if el >= LIMITS["seconds"]:
                    raise _Interrupted(TIMEOUT)
                if p is not None and el >= path_t:
                    bias = max(-bias_max, min(bias_max, bias + EE_GAIN * (goal - p)))
                    s.set_targets({name: min(max(goal + bias, lo), hi)})
                if el < path_t or err < best - tol / 4:
                    best, best_at = min(best, err), now
                elif now - best_at >= STALL_S:
                    status_key = "agent.res.joint_stalled"
                    break
                self._sleep(COMMAND_PERIOD)
        except _Interrupted as e:
            if e.status != TIMEOUT:
                raise
            a.status = TIMEOUT
            status_key = "agent.res.timeout_joint"
        # The result in the joint's own unit: degrees, or cm for a sliding joint.
        val = (lambda x: round(x * 100, 1)) if slide else (lambda x: round(math.degrees(x), 1))
        a.result = {"key": status_key + ("_m" if slide else ""),
                    "args": {"joint": _cut(name), "at": val(pos), "goal": val(goal)}}
        if at_limit:
            a.result["args"]["limit"] = True
            a.clipped = True

    def _run_gripper(self, a: AgentAction) -> None:
        """Ramp the gripper command from ``from`` to ``to`` at GRIPPER_RATE (opening per
        second), so it opens and closes slowly; a stop leaves it where the ramp got to. Then
        wait GRIPPER_WAIT for the fingers and read the opening back."""
        s = self.session
        ee, start, want = a.args["ee"], float(a.args["from"]), float(a.args["to"])
        path_t = abs(want - start) / GRIPPER_RATE
        t0 = self._clock()
        while True:
            self._check()
            el = self._clock() - t0
            a.progress = round(el, 2)
            u = 1.0 if path_t <= 0 else min(1.0, (el + COMMAND_PERIOD) / path_t)
            s.set_gripper(ee, start + u * (want - start))
            if u >= 1.0:
                break
            self._sleep(COMMAND_PERIOD)
        t1 = self._clock()
        while self._clock() - t1 < GRIPPER_WAIT:
            self._check()
            self._sleep(COMMAND_PERIOD)
        got = (s.snapshot().get("gripper") or {}).get(ee)
        a.result = {"key": "agent.res.gripper",
                    "args": {"want": round(want, 2),
                             "got": None if got is None else round(float(got), 2)}}

    def _run_skill(self, a: AgentAction) -> None:
        s = self.session
        name = a.args["name"]
        result = s.run_on_loop(lambda: s.lease.run_robot_skill(name, None), timeout=SKILL_TIMEOUT)
        # A layer skill takes the stream from the agent's lease (Priority.LAYER_SKILL) and
        # gives it back when it ends; the agent claims again then (it was its own skill).
        status = getattr(result, "status", None) or getattr(result, "ok", None)
        a.result = {"key": "agent.res.skill", "args": {"name": _cut(name),
                                                       "status": _cut(status)}}

    def _run_hold(self, a: AgentAction) -> None:
        self.session.hold()
        a.result = {"key": "agent.res.held", "args": {}}

    # ------------------------------------------------------------ audit

    def _write_log(self, a: AgentAction) -> None:
        if self.log_dir is None:
            return
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            day = time.strftime("%Y-%m-%d", time.localtime(a.started))
            events = [e for e in self.session.events(0)
                      if e.get("t") is not None and a.started - 0.5 <= e["t"] <= (a.ended or 0) + 0.5]
            line = {**a.as_dict(), "config": self.session.name, "events": events}
            with open(self.log_dir / f"{day}.jsonl", "a") as f:
                f.write(json.dumps(line, default=str) + "\n")
        except Exception:  # noqa: BLE001 - the audit must not break the action
            logger.warning("writing the agent log failed", exc_info=True)
