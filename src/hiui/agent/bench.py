"""Agent mode on a hiBench episode: the agent panel drives the evaluator of a run started here.

The run uses the ``hiui_agent`` policy (``examples/benchmark/hibench_policy.py``). Each episode
it serves the evaluator with hiRobot's ``serve_while`` (MCP over streamable HTTP on 127.0.0.1,
bearer token) and writes ``episode.json`` into the run's link directory: the server's url and
the task, no token. hiUI ends an episode by writing ``reply.json`` there.

- :class:`McpClient`: the few MCP calls needed, standard library only (hiUI does not depend on
  the ``mcp`` package): ``initialize``, ``notifications/initialized``, ``tools/call``. A reply
  may be JSON or SSE. Only ``http://127.0.0.1:<port>/...`` urls are used.
- :class:`BenchAgentRunner`: the same interface as :class:`hiui.agent.actions.AgentRunner` for the
  page (``submit`` / ``stop`` / ``get`` / ``last``, results as i18n keys), one action at a time,
  each within :data:`hiui.agent.actions.LIMITS`. The server side limits them again (hiRobot's MCP
  settings and the suite's safety gate) and the evaluator counts every step.

Groups: ``arm:<ee>`` (``move_to_pose``), ``gripper:<ee>``, ``joints`` (``send_actions`` in
``position``: one joint a step, the same buttons as :func:`hiui.agent.actions.capabilities`), ``base``
(``send_actions`` in ``base_velocity``: move and turn), ``other`` (hold) and ``episode``
(report success or failure: the agent's own claim, never scored). A suite that takes none of
these (motion latents) gets a note saying so. The e-stop sends MCP ``stop`` and locks the
runner until the run ends; there is no e-stop over MCP, so this is for simulated suites only,
which the policy and this runner both check.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlsplit

from hiui.agent.actions import (DONE, ESTOPPED, FAILED, GRIPPER_RATE, KEEP, LIMITS, REFUSED,
                                STOPPED, TAKEN_OVER, TIMEOUT, AgentAction, Busy, Refused, _cut,
                                arm_group, ee_request, gripper_group, gripper_request,
                                quat_angle, turned)

logger = logging.getLogger(__name__)

EPISODE_FILE = "episode.json"
REPLY_FILE = "reply.json"
#: The agent's action count for the episode (``{"episode", "agent_actions"}``): the policy
#: reports it as ``SelfReport.metrics["agent_actions"]`` (hiBench's ``self_metrics``).
ACTIONS_FILE = "actions.json"
#: The link file version this module reads (``v`` in episode.json).
LINK_VERSION = 1
#: Largest episode.json read, and largest MCP reply read (bytes).
EPISODE_MAX = 64 * 1024
REPLY_MAX = 16 * 1024 * 1024
#: Seconds one MCP request may take (a move is at most LIMITS["seconds"], plus queueing).
CALL_TIMEOUT = 60.0
#: How often the watcher reads episode.json.
WATCH_S = 0.2
PROTOCOL = "2025-06-18"
#: A move: speed along the path (m/s) and how close counts as there (m); a gripper
#: open or close is this many seconds of steps. Every step counts against the episode's
#: max_steps (LIBERO: 20 Hz, 300 steps): 10 cm/s is a 5 cm move in 10 steps.
EE_SPEED = 0.10
EE_TOL = 0.005
#: A turn: speed (rad/s, at most hiRobot's move_max_angular_speed, 1 by default) and how
#: close counts as there (rad).
EE_ROT_SPEED = math.radians(30.0)
EE_ROT_TOL = math.radians(1.0)
GRIPPER_S = 0.5
#: A base move: speed (m/s) and turn rate (deg/s). VLN-CE takes exactly these at its 1 Hz
#: (0.25 m forward, 15 degrees a turn in R2R); ``action_mode_info`` may lower them.
BASE_SPEED = 0.25
TURN_SPEED_DEG = 15.0
#: A joint step that has not got closer by a quarter of the tolerance over this many seconds
#: of simulated time has stalled (a position actuator's steady error).
JOINT_STALL_S = 1.0
#: Action modes no button can express (a learned motion space).
LATENT_MODES = ("motion_latent", "motion_clip")
#: The episode has ended (EPISODE_OVER, done, or the policy closed it).
EPISODE_OVER = "episode_over"
_URL_PATH = re.compile(r"^/[A-Za-z0-9_./-]{0,200}$")


class McpError(Exception):
    """An MCP request that failed: not reachable, refused (401), or a JSON-RPC error."""

    def __init__(self, message: str, gone: bool = False) -> None:
        super().__init__(message)
        self.gone = gone   # the server is not there any more (the episode has ended)


def check_url(url: Any) -> str:
    """``url`` when it is ``http://127.0.0.1:<port>/<path>``, else ``ValueError``."""
    if not isinstance(url, str) or len(url) > 300:
        raise ValueError("the MCP url must be a string")
    u = urlsplit(url)
    if (u.scheme != "http" or u.hostname != "127.0.0.1" or u.port is None or u.username
            or u.password or u.query or u.fragment or not _URL_PATH.match(u.path or "")):
        raise ValueError("the MCP url must be http://127.0.0.1:<port>/<path>")
    return url


def _rpc_messages(body: bytes, content_type: str) -> List[Any]:
    """The JSON-RPC messages of a reply: one JSON body, or the ``data:`` of SSE events."""
    if content_type.startswith("text/event-stream"):
        out, data = [], []
        for line in body.decode("utf-8", "replace").splitlines() + [""]:
            if line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
            elif not line and data:
                try:
                    out.append(json.loads("\n".join(data)))
                except ValueError:
                    pass
                data = []
        return out
    if not body:
        return []
    try:
        return [json.loads(body)]
    except ValueError:
        return []


class McpClient:
    """One MCP session with a hiRobot server (``url``, bearer ``token``); thread-safe."""

    def __init__(self, url: str, token: str, timeout: float = CALL_TIMEOUT) -> None:
        self.url = check_url(url)
        self._token = token
        self._timeout = timeout
        self._session: Optional[str] = None
        self._next = 1
        self._lock = threading.Lock()
        # Never through a proxy: the server is on this machine.
        self._open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def __repr__(self) -> str:   # never the token
        return f"McpClient({self.url!r})"

    def _post(self, msg: Dict[str, Any], timeout: Optional[float] = None) -> Any:
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self._token,
                   "mcp-protocol-version": PROTOCOL}
        if self._session:
            headers["mcp-session-id"] = self._session
        req = urllib.request.Request(self.url, json.dumps(msg).encode("utf-8"), headers,
                                     method="POST")
        try:
            with self._open(req, timeout=timeout or self._timeout) as r:
                sid = r.headers.get("mcp-session-id")
                if sid:
                    self._session = sid
                body = r.read(REPLY_MAX + 1)
                ctype = r.headers.get("content-type", "")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise McpError("the MCP server refused hiUI's token (401)") from None
            raise McpError(f"the MCP server answered HTTP {e.code}", gone=e.code == 404) from None
        except (urllib.error.URLError, OSError) as e:
            raise McpError(f"the MCP server is not reachable: {getattr(e, 'reason', e)}",
                           gone=True) from None
        if len(body) > REPLY_MAX:
            raise McpError("the MCP reply is too large")
        if "id" not in msg:
            return None
        for m in _rpc_messages(body, ctype):
            if isinstance(m, dict) and m.get("id") == msg["id"]:
                if "error" in m:
                    err = m["error"] if isinstance(m["error"], dict) else {}
                    raise McpError(f"MCP error {err.get('code')}: {_cut(err.get('message'))}")
                return m.get("result")
        raise McpError("the MCP reply had no answer to the request")

    def _request(self, method: str, params: Dict[str, Any],
                 timeout: Optional[float] = None) -> Any:
        with self._lock:
            rid, self._next = self._next, self._next + 1
        return self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
                          timeout)

    def connect(self) -> Dict[str, Any]:
        """``initialize`` and ``notifications/initialized``; the server's ``serverInfo``."""
        res = self._request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                           "clientInfo": {"name": "hiui", "version": "0"}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return (res or {}).get("serverInfo") or {}

    def tools(self) -> List[str]:
        res = self._request("tools/list", {}) or {}
        return [t.get("name") for t in res.get("tools") or [] if isinstance(t, dict)]

    def call(self, name: str, args: Optional[Dict[str, Any]] = None,
             timeout: Optional[float] = None) -> Dict[str, Any]:
        """A tool's ``structuredContent``: ``{ok, code, message, data, frames}``."""
        res = self._request("tools/call", {"name": name, "arguments": args or {}}, timeout)
        sc = (res or {}).get("structuredContent")
        if not isinstance(sc, dict) or "ok" not in sc:
            raise McpError(f"{name}: the MCP result has no structuredContent")
        return sc


def read_episode(link: Path) -> Optional[Dict[str, Any]]:
    """The policy's ``episode.json`` in ``link`` (checked), or ``None``."""
    p = Path(link) / EPISODE_FILE
    try:
        if p.stat().st_size > EPISODE_MAX:
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("v") != LINK_VERSION:
        return None
    if not isinstance(data.get("id"), str) or not re.match(r"^[0-9a-f]{1,64}$", data["id"]):
        return None
    out = {"id": data["id"], "state": "open" if data.get("state") == "open" else "closed",
           "reason": _cut(data.get("reason")), "simulated": data.get("simulated") is True,
           "benchmark": _cut(data.get("benchmark")), "instruction": str(data.get("instruction")
                                                                          or "")[:2000]}
    for k in ("task_id", "trial", "seed", "max_steps"):
        v = data.get(k)
        out[k] = v if isinstance(v, int) and not isinstance(v, bool) else None
    for k in ("max_wall_s", "wait_s"):
        v = data.get(k)
        out[k] = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) \
            and math.isfinite(v) else None
    try:
        out["url"] = check_url(data.get("url")) if out["state"] == "open" else None
    except ValueError:
        return None
    return out


def write_reply(link: Path, data: Dict[str, Any], name: str = REPLY_FILE) -> None:
    """Write ``reply.json`` (or ``name``) in ``link`` atomically (0600)."""
    path = Path(link) / name
    tmp = path.with_name(f".{name}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _pose(v: Any) -> Optional[List[float]]:
    if isinstance(v, list) and len(v) == 7 and all(
            isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
            for x in v):
        return [float(x) for x in v]
    return None


def _unit(v: Any) -> Optional[float]:
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
        return float(v)
    return None


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


class _Episode:
    """The episode the page drives: what episode.json said, the client, what was read."""

    def __init__(self, info: Dict[str, Any]) -> None:
        self.info = info
        self.id = info["id"]
        self.client: Optional[McpClient] = None
        self.error = ""
        self.closed = info["state"] != "open"
        self.reason = info.get("reason") or ""
        self.finished = False   # the agent reported success / failure
        self.desc: Dict[str, Any] = {}
        self.tools: set = set()
        self.obs: Dict[str, Any] = {}
        self.done = False
        #: The gripper opening last commanded per end effector (0 closed .. 1 open). Every
        #: action carries it: LIBERO takes the gripper as an absolute command, and the
        #: reading after closing on something wide (a can: 0.79) would open it again.
        self.grip_cmd: Dict[str, float] = {}
        #: Actions started on this episode (every kind but finish, which only reports), and
        #: by where they came from: "mcp" (an agent's tool call) or "page" (a click, by a
        #: person or a model driving the page; hiUI cannot tell which).
        self.actions = 0
        self.actions_by_via: Dict[str, int] = {}

    @property
    def open(self) -> bool:
        return not self.closed and not self.done and not self.finished and self.client is not None


class BenchAgentRunner:
    """Agent actions on the episodes of one hiBench run (see the module doc).

    ``link`` is the run's link directory, ``token`` its MCP token (kept here only, never in
    a page or a log), ``going()`` whether the run is still going. ``client`` makes the MCP
    client (tests). ``clock`` / ``log_dir`` as :class:`hiui.agent.actions.AgentRunner`.
    """

    def __init__(self, run_id: str, link: Path, token: str, going: Callable[[], bool],
                 log_dir: Optional[Path] = None,
                 client: Callable[[str, str], McpClient] = McpClient,
                 track: str = "standard") -> None:
        self.run_id = run_id
        #: The hibench track the run is on: its episodes' max_steps are that track's budget.
        self.track = track if track in ("standard", "agent") else "standard"
        self.link = Path(link)
        self._token = token
        self._going = going
        self._client = client
        self.log_dir = None if log_dir is None else Path(log_dir)
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._closed = threading.Event()
        self._next = 1
        self._current: Optional[AgentAction] = None
        self._interrupt = ""
        self.actions: Dict[int, AgentAction] = {}
        self.last: Optional[AgentAction] = None
        self.episode: Optional[_Episode] = None
        self.episodes = 0                 # episodes seen
        self.agent_control = True         # False after a person took over
        #: The episode a person took over in: the takeover ends with it (item 8 of the
        #: 2026-12-19 audit), so the next episode's clock does not run while nobody acts.
        self.taken_in: Optional[str] = None
        self.estopped = False             # until the run ends
        self._thread = threading.Thread(target=self._watch, daemon=True,
                                        name=f"hiui-bench-agent-{run_id}")
        self._thread.start()

    def __repr__(self) -> str:   # never the token
        return f"BenchAgentRunner({self.run_id!r})"

    # ------------------------------------------------------------ the episode

    @property
    def seen(self) -> bool:
        """Whether the run has opened an episode for the page (it uses the hiui_agent policy)."""
        return self.episodes > 0

    @property
    def going(self) -> bool:
        try:
            return bool(self._going())
        except Exception:  # noqa: BLE001
            return False

    @property
    def busy(self) -> bool:
        return self._current is not None

    def _watch(self) -> None:
        while not self._closed.wait(WATCH_S):
            try:
                self._poll()
            except Exception:  # noqa: BLE001 - keep watching
                logger.warning("reading the bench link failed", exc_info=True)

    def _poll(self) -> None:
        info = read_episode(self.link)
        if info is None:
            return
        ep = self.episode
        if ep is not None and ep.id == info["id"]:
            if info["state"] != "open" and not ep.closed:
                ep.closed, ep.reason = True, info["reason"]
                self._interrupt_now(EPISODE_OVER)
            return
        if info["state"] != "open":
            return
        new = _Episode(info)
        if not info["simulated"]:
            new.error = "the run's robot is not simulated: agent mode drives simulation only"
        else:
            try:
                c = self._client(info["url"], self._token)
                c.connect()
                desc = c.call("describe_robot")
                new.desc = (desc.get("data") or {}) if desc.get("ok") else {}
                new.tools = set(new.desc.get("tools") or [])
                new.client = c
                self._read_obs(new)
            except (McpError, ValueError) as e:
                new.error = _cut(str(e))
                new.client = None
        with self._lock:
            self.episode = new
            self.episodes += 1
            if not self.agent_control and self.taken_in != new.id:
                self.agent_control, self.taken_in = True, None

    def _read_obs(self, ep: _Episode) -> None:
        """Read the observation (the monitor shows a frame only when the policy side reads)."""
        if ep.client is None:
            return
        sc = ep.client.call("get_observation", {"images": False})
        self._take_obs(ep, sc)

    def _take_obs(self, ep: _Episode, sc: Dict[str, Any]) -> None:
        data = sc.get("data") or {}
        if isinstance(data.get("observation"), dict):
            ep.obs = data["observation"]
        if data.get("done") is True:
            ep.done = True
        if sc.get("code") == "EPISODE_OVER":
            ep.done = True
            ep.reason = _cut(data.get("reason")) or ep.reason

    def close(self) -> None:
        self._closed.set()
        self._interrupt_now(STOPPED)

    # ------------------------------------------------------------ what the page shows

    def capabilities(self) -> List[Dict[str, Any]]:
        """The action groups of the current episode (as :func:`hiui.agent.actions.capabilities`)."""
        ep = self.episode
        if ep is None or ep.client is None:
            return []
        modes = set(ep.desc.get("action_modes") or ())
        poses = ep.obs.get("ee_poses") or {}
        grips = ep.obs.get("gripper") or {}
        groups: List[Dict[str, Any]] = []
        for ee in sorted(poses):
            if "move_to_pose" not in ep.tools or _pose(poses[ee]) is None:
                continue
            groups.append(arm_group(ee))
        # The gripper rides on an arm action: a cartesian one (LIBERO), or a position one with
        # every joint where it is (RoboDojo's two X5 arms, position only).
        if "send_actions" in ep.tools and (modes & {"cartesian", "cartesian_delta"}
                                           or self.agent_joints(ep)):
            for ee in sorted(grips):
                if ee not in poses or _unit(grips[ee]) is None:
                    continue
                groups.append(gripper_group(ee))
        groups.extend(self._base_groups(ep))
        groups.extend(self._joint_groups(ep))
        groups.append({"id": "other", "title": {"key": "agent.group.other", "args": {}},
                       "buttons": [{"kind": "hold", "args": {},
                                    "label": {"key": "agent.btn.hold", "args": {}}}]})
        groups.append({"id": "episode", "title": {"key": "agent.group.episode", "args": {}},
                       "buttons": [{"kind": "finish", "args": {"success": True},
                                    "label": {"key": "agent.btn.report_success", "args": {}}},
                                   {"kind": "finish", "args": {"success": False},
                                    "label": {"key": "agent.btn.report_failure", "args": {}}}]})
        return groups

    @staticmethod
    def _base_groups(ep: _Episode) -> List[Dict[str, Any]]:
        """``base``: move and turn, when the suite takes ``base_velocity`` (``send_actions``)."""
        from hiui.agent.actions import MOVE_STEPS, TURN_STEPS

        modes = set(ep.desc.get("action_modes") or ())
        if "send_actions" not in ep.tools or "base_velocity" not in modes:
            return []
        buttons = []
        # Sideways only for a legged robot with joints (it walks sideways); a wheeled base refuses
        # it. A point agent with no joints (VLN-CE's cylinder) takes forward and turns only.
        # By kind, not by a lateral speed limit: hiBench's describe has none per axis
        # (``action_mode_info`` gives one range for all of [vx, vy, wz]). "quadruped" is the kind
        # a hiRobot body may declare; an older hiRobot calls every floating base "humanoid".
        point = not ep.desc.get("joints")
        sides = (("left", 0, 1), ("right", 0, -1)) \
            if ep.desc.get("kind") in ("humanoid", "quadruped") and not point else ()
        for key, dx, dy in (("forward", 1, 0),) + ((("back", -1, 0),) if not point else ()) + sides:
            for m in MOVE_STEPS:
                buttons.append({"kind": "move", "args": {"dx": dx * m, "dy": dy * m},
                                "label": {"key": f"agent.btn.{key}", "args": {"m": m}}})
        for key, sign in (("turn_left", 1), ("turn_right", -1)):
            for d in TURN_STEPS:
                buttons.append({"kind": "turn", "args": {"deg": sign * d},
                                "label": {"key": f"agent.btn.{key}", "args": {"deg": d}}})
        return [{"id": "base", "title": {"key": "agent.group.base", "args": {}},
                 "buttons": buttons}]

    @staticmethod
    def agent_joints(ep: _Episode) -> List[Dict[str, Any]]:
        """The joints the agent may step: ``{"name", "limit", "prismatic"}``, in robot order.

        When the suite takes ``position`` actions over ``send_actions`` and the observation
        names its joints; never a velocity-driven joint (a wheel), nor one the position mode
        drops (hiRobot's ``action_mode_info.position.ignored_joints``: a WBC's legs).
        """
        from hiui.agent.actions import prismatic

        modes = set(ep.desc.get("action_modes") or ())
        q = ep.obs.get("joint_pos")
        if "send_actions" not in ep.tools or "position" not in modes or not isinstance(q, dict):
            return []
        info = (ep.desc.get("action_mode_info") or {}).get("position")
        ignored = set(info.get("ignored_joints") or ()) if isinstance(info, dict) else set()
        out = []
        for j in ep.desc.get("joints") or ():
            name = j.get("name") if isinstance(j, dict) else None
            if not isinstance(name, str) or j.get("drive") == "velocity" \
                    or name in ignored or _unit(q.get(name)) is None:
                continue
            lim = j.get("position_limit")
            lim = ([float(lim[0]), float(lim[1])] if isinstance(lim, list) and len(lim) == 2
                   and _unit(lim[0]) is not None and _unit(lim[1]) is not None else None)
            out.append({"name": name, "limit": lim, "prismatic": prismatic(lim)})
        return out

    def _joint_groups(self, ep: _Episode) -> List[Dict[str, Any]]:
        """``joints`` / ``joints:<part>``: "+" and "-" per joint, as on a robot hiUI drives."""
        from hiui.agent.actions import JOINT_STEP_M, JOINT_STEP_RAD

        joints = self.agent_joints(ep)
        parts = [p for p in ep.desc.get("parts") or () if isinstance(p, str) and p]
        by_part: Dict[str, List[Dict[str, Any]]] = {}
        for j in joints:
            part = max((p for p in parts if j["name"].startswith(p + "/")), key=len, default="")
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

    def _joint_readings(self, ep: _Episode) -> Dict[str, Any]:
        q = ep.obs.get("joint_pos") or {}
        return {j["name"]: (round(float(q[j["name"]]) * 100, 1) if j["prismatic"]
                            else round(math.degrees(float(q[j["name"]])), 1))
                for j in self.agent_joints(ep)}

    def note(self) -> str:
        """An i18n key for why the episode has no motion buttons (``""`` when it has some)."""
        ep = self.episode
        if ep is None or ep.client is None:
            return ""
        if any(g["id"] not in ("other", "episode") for g in self.capabilities()):
            return ""
        if set(ep.desc.get("action_modes") or ()) & set(LATENT_MODES):
            return "agent.bench_note.latent"
        return "agent.bench_note.none"

    def why_not(self) -> str:
        """Why no action can run now (``""`` when one can)."""
        ep = self.episode
        if not self.going:
            return "the evaluation has ended"
        if self.estopped:
            return "e-stopped: the agent may not act until this evaluation ends"
        if ep is None:
            return "waiting for the evaluation's first episode"
        if ep.error:
            return ep.error
        if ep.finished:
            return "the agent reported this episode; waiting for the next one"
        if ep.closed or ep.done:
            why = f" ({ep.reason})" if ep.reason else ""
            return f"this episode has ended{why}; waiting for the next one"
        if not self.agent_control:
            return ("the agent does not hold the robot (a person took over); "
                    "a person must hand it back")
        return ""

    def why_key(self) -> Optional[Dict[str, Any]]:
        """:meth:`why_not` for the page, in its language (``{key, args}``), ``None`` when an
        action can run."""
        ep = self.episode
        if not self.going:
            return {"key": "agent.bench_why.ended", "args": {}}
        if self.estopped:
            return {"key": "agent.bench_why.estopped", "args": {}}
        if ep is None:
            return {"key": "agent.bench_why.waiting", "args": {}}
        if ep.error:
            return {"key": "agent.bench_why.error", "args": {"error": ep.error}}
        if ep.finished:
            return {"key": "agent.bench_why.finished", "args": {}}
        if ep.closed or ep.done:
            return {"key": "agent.bench_why.episode_ended", "args": {"reason": ep.reason or ""}}
        if not self.agent_control:
            return {"key": "agent.bench_why.taken_over", "args": {}}
        return None

    def bench_state(self) -> Dict[str, Any]:
        """The episode part of the agent panel's state (no url, no token)."""
        ep = self.episode
        info = ep.info if ep else {}
        return {"run": self.run_id, "going": self.going, "episodes": self.episodes,
                "track": self.track,
                "episode": None if ep is None else {
                    "benchmark": info.get("benchmark"), "task_id": info.get("task_id"),
                    "trial": info.get("trial"), "seed": info.get("seed"),
                    "instruction": info.get("instruction"),
                    "max_steps": info.get("max_steps"), "max_wall_s": info.get("max_wall_s"),
                    "wait_s": info.get("wait_s"),
                    "state": ("error" if ep.error else "finished" if ep.finished
                              else "ended" if ep.closed or ep.done else "open"),
                    "reason": ep.reason, "error": ep.error}}

    def page_state(self) -> Dict[str, Any]:
        """What ``GET /api/agent/state`` answers while the page drives this run."""
        ep = self.episode
        why = self.why_not()
        obs = ep.obs if ep else {}
        ee = {k: [round(float(x), 3) for x in p[:3]] for k, v in (obs.get("ee_poses") or {}).items()
              if (p := _pose(v)) is not None}
        grip = {k: round(g, 2) for k, v in (obs.get("gripper") or {}).items()
                if (g := _unit(v)) is not None}
        cur, last = self._current, self.last
        return {
            "source": "bench", "bench": self.bench_state(),
            "allowed": True, "why": "", "blocked": why,
            # The same reason in the page's language ({key, args}); None when it may act.
            "blocked_text": self.why_key() if why else None,
            "robot": _cut((ep.desc.get("name") if ep else None) or "hibench"),
            "kind": ep.desc.get("kind") if ep else None, "simulated": True,
            "holder": "hiui-agent" if self.agent_control else "hiui",
            "agent_control": self.agent_control, "lease_note": "",
            "estopped": self.estopped, "fault": "", "error": "",
            "battery": None, "max_joint_temperature": None, "skill_running": False,
            "base": None, "ee": ee, "gripper": grip,
            "camera": None, "cameras": [], "ik_note": "",
            # Where each joint of the joint groups is: degrees, or cm for a sliding joint.
            "joints": self._joint_readings(ep) if ep else {},
            # Why the episode has no motion buttons (an i18n key; "" when it has some).
            "bench_note": self.note() if self.going else "",
            "groups": self.capabilities() if self.going else [],
            "running": None if cur is None else cur.as_dict(),
            "last": None if last is None else last.as_dict(),
            "limits": dict(LIMITS)}

    # ------------------------------------------------------------ actions

    def submit(self, kind: str, args: Optional[Dict[str, Any]] = None,
               via: str = "page") -> AgentAction:
        """Start one action; :class:`Busy` while one runs, :class:`Refused` when it cannot."""
        args = dict(args or {})
        if kind not in ("ee", "gripper", "joint", "move", "turn", "hold", "finish"):
            raise Refused(f"unknown action kind {kind!r} for a hiBench episode "
                          "(ee, gripper, joint, move, turn, hold, finish)")
        why = self.why_not()
        if why:
            raise Refused(why)
        run, args, clipped = self._prepare(kind, args)
        with self._lock:
            if self._current is not None:
                raise Busy(f"action #{self._current.id} is still running")
            # Again under the lock: a takeover or e-stop between the check above and here
            # (interrupt() takes the lock) must refuse this action, not let it run.
            why = self.why_not()
            if why:
                raise Refused(why)
            ep = self.episode
            action = AgentAction(id=self._next, kind=kind, args=args, clipped=clipped,
                                 via=via)
            self._next += 1
            self._current = action
            self._stop_ev.clear()
            self._interrupt = ""
            counted = ep is not None and kind != "finish"
            if counted:
                ep.actions += 1
                ep.actions_by_via[via] = ep.actions_by_via.get(via, 0) + 1
                counts = {"episode": ep.id, "agent_actions": ep.actions,
                          "agent_actions_by_via": dict(ep.actions_by_via)}
        if counted:
            # Written when the action starts (atomically): the episode may end on it.
            try:
                write_reply(self.link, counts, ACTIONS_FILE)
            except OSError as e:
                logger.warning("agent: could not write %s: %s", ACTIONS_FILE, e)
        self.actions[action.id] = action
        for old in [k for k in self.actions if k <= action.id - KEEP]:
            del self.actions[old]
        threading.Thread(target=self._run, args=(action, run, ep), daemon=True,
                         name=f"hiui-bench-agent-{action.id}").start()
        return action

    def _prepare(self, kind: str, args: Dict[str, Any]):
        groups = {g["id"] for g in self.capabilities()}
        if kind == "ee":
            ee = args.get("ee")
            if f"arm:{ee}" not in groups:
                raise Refused(f"ee: this episode's robot takes no end effector moves for {ee!r}")
            run_args, clipped = ee_request(kind, args)
            return self._run_ee, run_args, clipped
        if kind == "gripper":
            ee = args.get("ee")
            if f"gripper:{ee}" not in groups:
                raise Refused(f"gripper: this episode's robot has no gripper {ee!r} "
                              "the agent may use")
            now = self._grip(self.episode).get(ee) if self.episode else None
            run_args, clipped = gripper_request(args, 0.0 if now is None else float(now))
            return self._run_gripper, run_args, clipped
        if kind == "joint":
            name = args.get("joint")
            js = {j["name"]: j for j in self.agent_joints(self.episode)} if self.episode else {}
            if name not in js:
                raise Refused(f"joint: {name!r} is not a joint the agent may move in this episode")
            d = _unit(args.get("d"))
            if d is None or d == 0:
                raise Refused("joint: d must be a finite number other than 0 (rad, or m)")
            cap = LIMITS["joint_m"] if js[name]["prismatic"] else LIMITS["joint_rad"]
            clipped = abs(d) > cap
            return self._run_joint, {"joint": name, "d": round(max(-cap, min(cap, d)), 4)}, clipped
        if kind in ("move", "turn"):
            if "base" not in groups:
                raise Refused(f"{kind}: this episode's robot takes no base velocity")
            buttons = next(g["buttons"] for g in self.capabilities() if g["id"] == "base")
            if kind == "move":
                dx, dy = _unit(args.get("dx")), _unit(args.get("dy"))
                if dx is None or dy is None or math.hypot(dx, dy) == 0:
                    raise Refused("move: dx and dy must be finite and not both 0 (m)")
                if dy and not any(b["kind"] == "move" and b["args"]["dy"] for b in buttons):
                    raise Refused("move: this robot does not move sideways")
                if dx < 0 and not any(b["kind"] == "move" and b["args"]["dx"] < 0
                                      for b in buttons):
                    raise Refused("move: this robot does not move backwards")
                dist = math.hypot(dx, dy)
                clipped = dist > LIMITS["move_m"]
                if clipped:
                    dx, dy = dx * LIMITS["move_m"] / dist, dy * LIMITS["move_m"] / dist
                return self._run_base, {"dx": round(dx, 4), "dy": round(dy, 4)}, clipped
            d = _unit(args.get("deg"))
            if d is None or d == 0:
                raise Refused("turn: deg must be a finite number other than 0")
            clipped = abs(d) > LIMITS["turn_deg"]
            d = max(-LIMITS["turn_deg"], min(LIMITS["turn_deg"], d))
            return self._run_base, {"deg": round(d, 2)}, clipped
        if kind == "finish":
            ok = args.get("success")
            if not isinstance(ok, bool):
                raise Refused("finish: success must be true or false")
            return self._run_finish, {"success": ok}, False
        return self._run_hold, {}, False

    def _run(self, a: AgentAction, run: Callable, ep: _Episode) -> None:
        try:
            run(a, ep)
            if self._interrupt and a.status == "running":
                self._ended_early(a, self._interrupt)
            elif a.status == "running":
                a.status = DONE
        except McpError as e:
            if e.gone or ep.closed:
                self._ended_early(a, EPISODE_OVER)
            else:
                a.status, a.detail = REFUSED, _cut(str(e))
                a.result = {"key": "agent.res.refused", "args": {}}
        except Exception as e:  # noqa: BLE001 - say what happened
            a.status, a.detail = FAILED, _cut(f"{type(e).__name__}: {e}")
            a.result = {"key": "agent.res.refused", "args": {}}
        finally:
            a.ended = time.time()
            if a.status == "running":
                a.status = FAILED
            with self._lock:
                self._current = None
                self.last = a
            self._write_log(a, ep)

    def _ended_early(self, a: AgentAction, status: str) -> None:
        if status == EPISODE_OVER:
            a.status = EPISODE_OVER
            a.result = {"key": "agent.res.episode_over", "args": {}}
        else:
            a.status = status
            a.result = {"key": f"agent.res.{status}", "args": {}}

    def _check(self, a: AgentAction, sc: Dict[str, Any], ep: _Episode) -> bool:
        """Take a tool result; ``True`` when it ran. Fills ``a`` when it did not."""
        self._take_obs(ep, sc)
        if sc.get("code") == "EPISODE_OVER":
            self._ended_early(a, EPISODE_OVER)
            return False
        if not sc.get("ok"):
            a.status = REFUSED
            a.detail = _cut(f"{sc.get('code')}: {sc.get('message')}")
            a.result = {"key": "agent.res.refused", "args": {}}
            return False
        return True

    def _run_ee(self, a: AgentAction, ep: _Episode) -> None:
        ee = a.args["ee"]
        start = _pose((ep.obs.get("ee_poses") or {}).get(ee))
        if start is None:
            raise McpError(f"no pose of end effector {ee!r} in the observation")
        goal = list(start)
        turn = a.args.get("rot_deg")
        if turn is not None:
            # A turn about the end effector's own point, the position kept: move_to_pose with
            # an orientation target (hiRobot's ee_poses order [x, y, z, qx, qy, qz, qw]).
            goal[3:] = turned(start[3:], [math.radians(float(x)) for x in turn])
            args: Dict[str, Any] = {
                "targets": {ee: goal}, "position_tolerance": EE_TOL,
                "orientation_tolerance": EE_ROT_TOL, "max_linear_speed": EE_SPEED,
                "max_angular_speed": EE_ROT_SPEED, "timeout": LIMITS["seconds"],
                "images": False}
        else:
            for i in range(3):
                goal[i] += a.args["d"][i]
            args = {"targets": {ee: goal}, "position_tolerance": EE_TOL,
                    "orientation_tolerance": None, "max_linear_speed": EE_SPEED,
                    "timeout": LIMITS["seconds"], "images": False}
        grip = self._grip(ep)
        if ee in grip:
            args["gripper"] = {ee: grip[ee]}   # suites such as LIBERO need it in every action
        sc = ep.client.call("move_to_pose", args, timeout=LIMITS["seconds"] + CALL_TIMEOUT)
        if not self._check(a, sc, ep):
            return
        data = sc.get("data") or {}
        err = ((data.get("errors") or {}).get(ee) or {}).get("position_m")
        end = _pose((ep.obs.get("ee_poses") or {}).get(ee))   # _check took the new obs
        stopped = data.get("stopped")
        if turn is not None:
            rad = ((data.get("errors") or {}).get(ee) or {}).get("orientation_rad")
            res = (math.degrees(quat_angle(end[3:], goal[3:])) if end is not None
                   else None if _unit(rad) is None else math.degrees(float(rad)))
            deg = {"turned_deg": None if end is None
                   else round(math.degrees(quat_angle(start[3:], end[3:])), 1),
                   "residual_deg": None if res is None else round(res, 1)}
            if stopped == "reached":
                a.result = {"key": "agent.res.ee_turned", "args": deg}
            elif stopped == "timeout":
                a.status = TIMEOUT
                a.result = {"key": "agent.res.timeout_ee_turn", "args": deg}
            elif stopped == "stop":
                self._ended_early(a, self._interrupt or STOPPED)
            else:
                a.result = {"key": "agent.res.ee_turn_stalled", "args": deg}
            return
        # How far it went and how far from the goal it stopped (not one number: a model
        # reads a lone "mm" as the distance moved).
        mm = {"moved_mm": None if end is None else round(1000 * math.dist(start[:3], end[:3]), 1),
              "residual_mm": None if _unit(err) is None else round(float(err) * 1000, 1)}
        if stopped == "reached":
            a.result = {"key": "agent.res.ee_done", "args": mm}
        elif stopped == "timeout":
            a.status = TIMEOUT
            a.result = {"key": "agent.res.timeout_ee", "args": mm}
        elif stopped == "stop":
            self._ended_early(a, self._interrupt or STOPPED)
        else:
            a.result = {"key": "agent.res.ee_stalled", "args": mm}

    def _run_gripper(self, a: AgentAction, ep: _Episode) -> None:
        """Ramp the gripper from ``from`` to ``to`` at GRIPPER_RATE (opening per second of
        simulated time), one command per step, then GRIPPER_S more steps for the fingers.
        Every step counts against the episode's max_steps: a 25 % step at 20 Hz is 10 + 10."""
        ee, start, want = a.args["ee"], float(a.args["from"]), float(a.args["to"])
        pose = _pose((ep.obs.get("ee_poses") or {}).get(ee))
        modes = set(ep.desc.get("action_modes") or ())

        names = [x.get("name") for x in ep.desc.get("joints") or () if isinstance(x, dict)]
        q = {n: float(v) for n, v in (ep.obs.get("joint_pos") or {}).items()
             if n in names and _unit(v) is not None}
        cart = bool(modes & {"cartesian", "cartesian_delta"})
        others = {k: v for k, v in self._grip(ep).items() if k != ee}

        def action(g: float) -> Dict[str, Any]:
            if not cart:   # position only: the joints held where they are, both grippers sent
                return {"mode": "position", "joint_target": q, "gripper": {**others, ee: g}}
            if "cartesian" in modes and pose is not None:
                return {"mode": "cartesian", "ee_targets": {ee: pose}, "gripper": {ee: g}}
            return {"mode": "cartesian_delta", "ee_targets": {ee: [0.0] * 6}, "gripper": {ee: g}}
        hz, per = self._hz(ep), self._per(ep)
        ramp = round(abs(want - start) / GRIPPER_RATE * hz)
        steps = [start + (want - start) * min(1.0, (i + 1) / ramp) for i in range(ramp)]
        steps += [want] * max(1, round(GRIPPER_S * hz))
        i = 0
        while i < len(steps):
            if self._interrupt:
                return
            chunk = [round(g, 4) for g in steps[i:i + per]]
            # Before sending: an interrupted ramp holds where it got to, not where it began.
            ep.grip_cmd[ee] = chunk[-1]
            sc = ep.client.call("send_actions", {"actions": [action(g) for g in chunk],
                                                 "images": False})
            if not self._check(a, sc, ep):
                return
            data = sc.get("data") or {}
            if data.get("stopped") == "stop":
                self._ended_early(a, self._interrupt or STOPPED)
                return
            i += len(chunk)
            a.progress = round(i / hz, 2)
            if ep.done:
                break
        got = _unit((ep.obs.get("gripper") or {}).get(ee))
        a.result = {"key": "agent.res.gripper",
                    "args": {"want": round(want, 2), "got": None if got is None else round(got, 2)}}

    @staticmethod
    def _grip(ep: _Episode) -> Dict[str, float]:
        """The gripper command an arm or joint move carries, per end effector: the last one
        commanded, or the reading for one not commanded yet this episode."""
        out = {k: g for k, v in (ep.obs.get("gripper") or {}).items()
               if (g := _unit(v)) is not None}
        out.update(ep.grip_cmd)
        return out

    @staticmethod
    def _hz(ep: _Episode) -> float:
        hz = ep.desc.get("control_hz")
        return float(hz) if _unit(hz) and hz > 0 else 10.0

    @staticmethod
    def _per(ep: _Episode) -> int:
        per = ep.desc.get("max_steps")
        return per if isinstance(per, int) and per > 0 else 5

    def _send(self, a: AgentAction, ep: _Episode, action: Dict[str, Any], n: int) -> bool:
        """``n`` steps of ``action`` (one ``send_actions``); ``True`` when they all ran."""
        sc = ep.client.call("send_actions", {"actions": [action] * n, "images": False})
        if not self._check(a, sc, ep):
            return False
        if (sc.get("data") or {}).get("stopped") == "stop":
            self._ended_early(a, self._interrupt or STOPPED)
            return False
        return True

    def _run_joint(self, a: AgentAction, ep: _Episode) -> None:
        """Step one joint by ``d`` from where it is, inside its limits: ``position`` actions
        with every joint (the others where they are), a few steps per ``send_actions``, until
        within the tolerance, stalled, or ``LIMITS["seconds"]`` of simulated time."""
        from hiui.agent.actions import JOINT_TOL_M, JOINT_TOL_RAD

        name, d = a.args["joint"], float(a.args["d"])
        j = next(x for x in self.agent_joints(ep) if x["name"] == name)
        slide = j["prismatic"]
        q = {k: float(v) for k, v in (ep.obs.get("joint_pos") or {}).items()
             if _unit(v) is not None}
        start = q[name]
        goal = start + d
        at_limit = False
        if j["limit"]:
            kept = min(max(goal, j["limit"][0]), j["limit"][1])
            at_limit, goal = kept != goal, kept
        names = [x.get("name") for x in ep.desc.get("joints") or () if isinstance(x, dict)]
        target = {n: q[n] for n in names if n in q}
        target[name] = goal
        action: Dict[str, Any] = {"mode": "position", "joint_target": target}
        grip = self._grip(ep)
        if grip:
            action["gripper"] = grip   # suites such as LIBERO need it in every action
        hz, tol = self._hz(ep), JOINT_TOL_M if slide else JOINT_TOL_RAD
        chunk = max(1, min(self._per(ep), round(hz * 0.2)))
        left = max(1, round(LIMITS["seconds"] * hz))
        stall = max(1, round(JOINT_STALL_S * hz))
        pos, best, since = start, abs(goal - start), 0
        key = "agent.res.timeout_joint"
        while left > 0:
            if self._interrupt:
                return
            n = min(chunk, left)
            if not self._send(a, ep, action, n):
                return
            left -= n
            p = _unit((ep.obs.get("joint_pos") or {}).get(name))
            if p is not None:
                pos = p
            err = abs(goal - pos)
            if err <= tol:
                key = "agent.res.joint"
                break
            if err < best - tol / 4:
                best, since = err, 0
            else:
                since += n
                if since >= stall:
                    key = "agent.res.joint_stalled"
                    break
            if ep.done:
                break
        if key == "agent.res.timeout_joint" and not ep.done:
            a.status = TIMEOUT
        val = (lambda x: round(x * 100, 1)) if slide else (lambda x: round(math.degrees(x), 1))
        a.result = {"key": key + ("_m" if slide else ""),
                    "args": {"joint": _cut(name), "at": val(pos), "goal": val(goal)}}
        if at_limit:
            a.result["args"]["limit"] = True
            a.clipped = True

    def _run_base(self, a: AgentAction, ep: _Episode) -> None:
        """A move (``dx``, ``dy``, m) or a turn (``deg``): ``base_velocity`` at
        :data:`BASE_SPEED` / :data:`TURN_SPEED_DEG` for as many control steps as the distance
        takes, then nothing more: hiRobot holds after ``send_actions`` (and a zero velocity is
        STOP in VLN-CE). The result is measured when the observation has the base pose."""
        hz = self._hz(ep)
        turn = "deg" in a.args
        if turn:
            amount, speed = math.radians(abs(a.args["deg"])), math.radians(TURN_SPEED_DEG)
        else:
            amount, speed = math.hypot(a.args["dx"], a.args["dy"]), BASE_SPEED
        ticks = max(1, round(amount / speed * hz))
        rate = amount / (ticks / hz)   # the speed that covers it exactly in whole steps
        if turn:
            vel = [0.0, 0.0, math.copysign(rate, a.args["deg"])]
        else:
            vel = [rate * a.args["dx"] / amount, rate * a.args["dy"] / amount, 0.0]
        before = self._base_pose(ep)
        t0, left = time.time(), ticks
        while left > 0:
            if self._interrupt:
                return
            n = min(self._per(ep), left)
            if not self._send(a, ep, {"mode": "base_velocity", "base_velocity": vel}, n):
                return
            left -= n
            if ep.done:
                break
        after = self._base_pose(ep)
        elapsed = round(time.time() - t0, 1)
        closed = before is not None and after is not None
        if turn:
            done = (math.degrees(abs(_wrap(after[2] - before[2]))) if closed
                    else math.degrees(rate) * (ticks - left) / hz)
            a.result = {"key": "agent.res.turned" + ("" if closed else "_open"),
                        "args": {"deg": round(done, 1), "s": elapsed}}
        else:
            done = (math.hypot(after[0] - before[0], after[1] - before[1]) if closed
                    else rate * (ticks - left) / hz)
            a.result = {"key": "agent.res.moved" + ("" if closed else "_open"),
                        "args": {"m": round(done, 2), "s": elapsed}}

    @staticmethod
    def _base_pose(ep: _Episode) -> Optional[List[float]]:
        """``[x, y, yaw]`` of the base from the observation, or ``None``."""
        p, o = ep.obs.get("base_position"), ep.obs.get("base_orientation")
        if not (isinstance(p, list) and len(p) >= 2 and isinstance(o, list) and len(o) == 4):
            return None
        if any(_unit(v) is None for v in list(p[:2]) + list(o)):
            return None
        x, y, z, w = (float(v) for v in o)
        return [float(p[0]), float(p[1]),
                math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))]

    def _run_hold(self, a: AgentAction, ep: _Episode) -> None:
        sc = ep.client.call("hold")
        if self._check(a, sc, ep):
            self._read_obs(ep)
            a.result = {"key": "agent.res.held", "args": {}}

    def _run_finish(self, a: AgentAction, ep: _Episode) -> None:
        ok = a.args["success"]
        write_reply(self.link, {"episode": ep.id, "kind": "finish", "success": ok,
                                "summary": f"the agent reported {'success' if ok else 'failure'} "
                                           "from hiUI's agent panel"})
        ep.finished = True
        a.result = {"key": f"agent.res.reported_{'success' if ok else 'failure'}", "args": {}}

    def end_episode(self) -> bool:
        """A person ends the current episode (no verdict). ``False`` when none is open."""
        ep = self.episode
        if ep is None or ep.closed or ep.finished:
            return False
        self._interrupt_now(STOPPED)
        write_reply(self.link, {"episode": ep.id, "kind": "end"})
        ep.finished = True
        return True

    # ------------------------------------------------------------ stop, take over, e-stop

    def _interrupt_now(self, status: str) -> None:
        """End the running action as ``status``: MCP ``stop`` interrupts a move or a chunk
        (hiRobot holds after it), then ``hold``."""
        if self._current is not None:
            self._interrupt = status
        self._stop_ev.set()
        ep = self.episode
        if status == EPISODE_OVER or ep is None or ep.client is None or ep.closed:
            return
        for tool in ("stop", "hold") if self._current is not None else ("hold",):
            try:
                ep.client.call(tool, timeout=10.0)
            except McpError:
                break

    def _wait_idle(self, timeout: float = 3.0) -> None:
        t0 = time.monotonic()
        while self._current is not None and time.monotonic() - t0 < timeout:
            time.sleep(0.02)

    def stop(self) -> Optional[AgentAction]:
        """Stop the running action (it ends ``stopped``) and hold; the action, if any."""
        cur = self._current
        self._interrupt_now(STOPPED)
        self._wait_idle()
        return cur

    def interrupt(self, status: str) -> None:
        """``estopped`` (locks this runner until the run ends) or ``taken_over`` (until a
        person hands it back, or the episode ends: a new episode starts with the agent)."""
        with self._lock:
            if status == ESTOPPED:
                self.estopped = True
            elif status == TAKEN_OVER:
                self.agent_control = False
                self.taken_in = self.episode.id if self.episode is not None else None
        self._interrupt_now(status)

    def hand_back(self) -> None:
        """A person hands the robot back to the agent (not after an e-stop)."""
        with self._lock:
            self.agent_control, self.taken_in = True, None

    def get(self, action_id: int) -> Optional[AgentAction]:
        return self.actions.get(action_id)

    def _write_log(self, a: AgentAction, ep: _Episode) -> None:
        if self.log_dir is None:
            return
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            day = time.strftime("%Y-%m-%d", time.localtime(a.started))
            info = ep.info
            line = {**a.as_dict(), "source": "bench", "run": self.run_id,
                    "episode": {k: info.get(k) for k in ("benchmark", "task_id", "trial", "seed")}}
            with open(self.log_dir / f"{day}.jsonl", "a") as f:
                f.write(json.dumps(line, default=str) + "\n")
        except Exception:  # noqa: BLE001 - the audit must not break the action
            logger.warning("writing the agent log failed", exc_info=True)
