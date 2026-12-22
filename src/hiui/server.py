"""The hiUI web server: the HTTP API, the live WebSocket and the static UI."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from hiui import presets
from hiui.agent import actions as agent_mod
from hiui.agent import bench as benchagent
from hiui.agent import mcp as mcp_mod
from hiui.auth import COOKIE, SESSION_TTL, AuthError, TokenStore, UserStore, tokens_path
from hiui.bench import catalog as benchcatalog
from hiui.bench import live as benchlive
from hiui.bench import results as bench
from hiui.bench import run as benchrun
from hiui.data import datasets, viz
from hiui.robot import depth as depth_mod
from hiui.robot import model3d, motion
from hiui.robot.model3d import safe_detail
from hiui.robot.session import MODES, Session, sim_plan

logger = logging.getLogger(__name__)

WEB = Path(__file__).parent / "web"

#: How often the WebSocket pushes observations / status (Hz).
STREAM_HZ = 20.0
STATUS_HZ = 1.0
#: Camera frames wider than this are scaled down before JPEG encoding.
CAMERA_WIDTH = 640
#: Camera frames per second, on the WebSocket and the MJPEG URLs.
CAMERA_HZ = 15.0
#: Most camera views one WebSocket may ask for at once.
CAMERA_VIEWS_MAX = 16


def camera_frame(s: Session, view: str):
    """The latest image of ``view``: a camera name, or ``depth:<name>`` for its depth image."""
    if view.startswith("depth:"):
        return s.latest_depth(view[6:])
    return s.latest_image(view)


def camera_jpeg(view: str, img, near: float = depth_mod.NEAR,
                far: float = depth_mod.FAR) -> Optional[bytes]:
    """``img`` (from ``camera_frame(s, view)``) as JPEG, or None without OpenCV.

    Depth is drawn in false colour, ``near``..``far`` m. Frames wider than ``CAMERA_WIDTH``
    are scaled down (depth by nearest, so "no reading" is not blended into its neighbours).
    """
    try:
        import cv2
    except ImportError:
        return None
    depth = view.startswith("depth:")
    if img.shape[1] > CAMERA_WIDTH:
        h = round(img.shape[0] * CAMERA_WIDTH / img.shape[1])
        img = cv2.resize(img, (CAMERA_WIDTH, h),
                         interpolation=cv2.INTER_NEAREST if depth else cv2.INTER_AREA)
    img = depth_mod.colorize(img, near, far) if depth else img[..., ::-1]
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return jpg.tobytes() if ok else None


class ConnectRequest(BaseModel):
    config: str
    mode: str = "sim"
    overrides: Dict[str, Any] = Field(default_factory=dict)
    #: Connect for agent mode (sim only): the agent takes the robot, an arm gets IK.
    agent: bool = False


class AgentActionRequest(BaseModel):
    #: ``move`` / ``turn`` / ``ee`` / ``gripper`` / ``skill`` / ``hold`` (hiui.agent.actions); on a
    #: hiBench episode ``ee`` / ``gripper`` / ``hold`` / ``finish`` (hiui.agent.bench).
    kind: str
    args: Dict[str, Any] = Field(default_factory=dict)


class RoleRequest(BaseModel):
    #: ``user`` or ``agent`` (hiui.auth.ROLES).
    role: str


class TargetsRequest(BaseModel):
    targets: Dict[str, float]


class VelocityRequest(BaseModel):
    #: ``[vx, vy, wz]`` in the robot's body frame (m/s, m/s, rad/s); all zeros stops.
    velocity: List[float]


class JointVelocityRequest(BaseModel):
    #: Velocity-driven joint (a wheel) -> rad/s; the page repeats it while a slider is held.
    velocities: Dict[str, float]


class GripperRequest(BaseModel):
    #: End effector -> opening, 0 closed .. 1 open (a hand: all its fingers together).
    openings: Dict[str, float]


class MotionRequest(BaseModel):
    #: A motion control of the session's base config, or ``"none"`` (joint control).
    id: str


class Credentials(BaseModel):
    name: str
    password: str
    setup_code: str = ""


class SkillRequest(BaseModel):
    args: Dict[str, Any] = Field(default_factory=dict)


class ModelMissing(Exception):
    """A sim config's model file is not installed; ``str()`` is :func:`missing_model`'s text."""


def model_hint(path: str) -> str:
    """How to put the missing model file ``path`` in place, in one sentence.

    hiRobot's ``hirobot.assets.fetch_hint`` (hand-placed models such as RoboParty RP1 get
    their setup steps), else, if it fails, a generic hint.
    """
    from hirobot.assets import fetch_hint

    try:
        return str(fetch_hint(path))
    except Exception:  # noqa: BLE001 - a hint must not break the picker
        pass
    return "Download it with `hirobot assets fetch`, or see `hirobot assets list`."


def missing_model(config: str) -> str:
    """Why ``config`` (a ``*_mujoco`` preset) cannot start: a body's model file is not
    there, with :func:`model_hint`; ``""`` when every file is there. Reads the config
    only, so it is as quick as listing it."""
    from hirobot.loading.tree import DeviceSpec, load_robot

    try:
        spec = load_robot(config)
    except Exception:  # noqa: BLE001 - the embodiment error is reported already
        return ""
    for path, dev in spec.root.walk():
        if not (isinstance(dev, DeviceSpec) and dev.kind == "body"):
            continue
        model = dev.fields.get("model") or {}
        f = model.get("mjcf") or model.get("urdf")
        if not f:
            continue
        if str(f).startswith("pkg://"):
            # hiRobot resolves a pkg:// path to a file when the package is installed and
            # leaves it as written when it is not; the hint names the package to install.
            return f"model of {path} not installed: {os.path.basename(str(f))}. {model_hint(f)}"
        f = os.path.expanduser(str(f))
        if not os.path.isfile(f):
            # The file by its base name (no local path for the browser); the hint whole,
            # since its clone command and URL are what to copy.
            return f"model of {path} not installed: {os.path.basename(f)}. {model_hint(f)}"
    return ""


@functools.lru_cache(maxsize=None)
def _sim_facts(config: str) -> Dict[str, Any]:
    """What "sim" mode gives ``config``: ``sim`` (MuJoCo), ``sim_only`` (a config with its
    own ``sim:``, a simulator only) and ``sim_why`` (why it runs the toy body instead).

    The MuJoCo robot is built (not connected) to catch a config the simulation rejects;
    that takes milliseconds. A model that fails only when the world starts is caught at
    connect time, where the session falls back to the toy body.
    """
    backend, sim, why = sim_plan(config)
    if backend == "mujoco":
        from hirobot import make_robot

        try:
            make_robot(config, sim=sim)
        except Exception as e:  # noqa: BLE001 - listed as the toy, with the reason
            backend, why = "toy", f"{type(e).__name__}: {e}"
    return {"sim": backend != "toy", "sim_only": backend == "preset",
            "sim_why": safe_detail(why) if why else ""}


def _model_missing(config: str) -> str:
    """:func:`missing_model` for a ``*_mujoco`` preset (other configs fall back to the toy
    body), checked each time: a model installed while hiUI runs is seen at once."""
    if not _sim_facts(config)["sim_only"]:
        return ""
    return missing_model(config)


def _welded(config: str) -> bool:
    """Whether "sim" mode welds every floating base of ``config`` in place: a preset whose
    ``sim.fixed_base`` names each floating body, or a config hiUI simulates itself
    (:func:`sim_plan`, which welds them). ``False`` for a config with no floating base."""
    from hirobot.loading.tree import DeviceSpec, load_robot

    try:
        spec = load_robot(config)
    except Exception:  # noqa: BLE001 - not a candidate
        return False
    floating = {p for p, d in spec.root.walk() if isinstance(d, DeviceSpec)
                and d.kind == "body" and d.fields.get("floating_base")}
    if not floating or any(t == "wbc" for t in _layer_types(config)):
        return False
    if spec.sim is not None:
        fixed = spec.sim.get("fixed_base") if isinstance(spec.sim, Mapping) else None
        return floating <= {str(p).strip("/") for p in (fixed or ())}
    backend, sim, _ = sim_plan(config)
    return backend == "mujoco" and floating <= set((sim or {}).get("fixed_base") or ())


def _agent_alternative(name: str) -> Optional[Tuple[str, str]]:
    """For a picker config agent mode refuses (it falls without a balance controller): what
    to use instead, ``(config, "wbc" | "fixed")``.

    First a motion control of it (:mod:`hiui.robot.motion`: a config whose ``defaults:`` is it and
    whose ``layers:`` hold a ``wbc`` layer, hiWBC's ``mondo_beni_loco``), else a config of
    the same robot model whose base sim mode welds in place (:func:`_welded`), the one named
    like it without ``_mujoco`` first. Configs whose model file is missing are skipped.
    ``None`` when there is neither.
    """
    index = _motion_index()
    refs = _picker_refs()
    ref = dict(refs)
    base = motion.base_of(name, index)
    for o in index.get(base or name) or ():
        if o["id"] != name and o["id"] in ref and not _model_missing(base or name):
            return o["id"], "wbc"
    robots = motion.robot_names(refs)
    robot = robots.get(name)
    if robot is None:
        return None
    plain = name[:-len("_mujoco")] if name.endswith("_mujoco") else None
    same = [n for n, _ in refs if n != name and robots.get(n) == robot]
    same.sort(key=lambda n: n != plain)   # stable: picker order after the plain name
    for n in same:
        if _welded(ref[n]) and not _model_missing(ref[n]):
            return n, "fixed"
    return None


def _layer_types(config: str) -> list:
    """The ``type`` of each layer in ``config``'s ``layers:`` (``["wbc"]`` for hiWBC)."""
    from hirobot.loading.tree import load_robot

    try:
        return [str(s.get("type", "?")) for s in load_robot(config).layers]
    except Exception:  # noqa: BLE001 - the embodiment error is reported already
        return []


def _plugin_configs() -> Dict[str, str]:
    """Name -> file of robot configs other packages ship: hiWBC's ``robot_configs()``.

    A stand-in until hiRobot 0.0.9 lists them itself (its ``hirobot.configs`` entry
    point); a name hiRobot already lists is skipped here.
    """
    try:
        from hiwbc import robot_configs
    except ImportError:
        return {}
    try:
        return {str(k): str(v) for k, v in robot_configs().items()}
    except Exception as e:  # noqa: BLE001 - a broken plugin must not hide the built-ins
        logger.warning("hiwbc.robot_configs() failed: %s", e)
        return {}


def _config_ref(name: str) -> str:
    """What to build for the config ``name`` from the picker: a plugin config's file."""
    return _plugin_configs().get(name, name)


def _picker_refs() -> motion.Refs:
    """``(name, ref)`` of each robot config hiRobot lists, then those plugins ship."""
    from hirobot import available_configs

    refs = {n.split("/", 1)[1]: n.split("/", 1)[1] for n in available_configs("robots")}
    for n, path in _plugin_configs().items():
        refs.setdefault(n, path)
    return tuple(refs.items())


def _motion_index() -> Dict[str, List[Dict[str, Any]]]:
    """:func:`hiui.robot.motion.motion_index` of the picker's configs."""
    return motion.motion_index(_picker_refs())


#: The robot picker shows one config per kind of robot by default (``featured`` in
#: ``GET /api/configs``, the value is the category's i18n key ``cat.<value>``); the page's
#: "Show all" and any search list every config, kept for full tests. Which configs, their
#: order, default motion controls and ``ui`` are in ``presets.yaml`` (:mod:`hiui.presets`).
#: A featured config the installed hiRobot / hiWBC does not ship is not listed.
featured_configs = presets.featured_configs

#: Robots the picker lists under "Robot dog" (``group`` in ``GET /api/configs``). hiRobot's
#: ``kind`` has only ``arm`` and ``humanoid`` (a legged base is ``humanoid``), so the page
#: groups quadrupeds itself, by robot id.
DOG_ROBOTS = ("unitree-go2",)


def picker_group(robot: str, kind: str) -> str:
    """The picker's filter group: ``dog`` for a quadruped (``kind`` ``quadruped``, which a hiRobot
    body may declare, or a robot in :data:`DOG_ROBOTS`: an older hiRobot derives ``kind`` from
    ``floating_base`` alone, so its Go2 says ``humanoid``), else ``kind``."""
    return "dog" if kind == "quadruped" or robot in DOG_ROBOTS else kind


def _default_motion(name: str, index: Mapping[str, List[Dict[str, Any]]],
                    p: Optional[Mapping[str, Any]] = None) -> Optional[str]:
    """The presets' ``default_motion`` of ``name`` (the motion control it connects with, so it
    stands and walks; the Motion page switches it off) when it is one of its motion controls,
    else ``None``."""
    want = presets.default_motion(name, p)
    return want if want in [o["id"] for o in index.get(name) or ()] else None


def _session_ui(name: str) -> Dict[str, Any]:
    """``ui`` of the session's picker config ``name``: a motion control takes its base's (a
    featured config's ``hide`` holds for the motion controls it lists, as on the picker), its
    own ``ui`` keys over that."""
    p = presets.load()
    index = _motion_index()
    base = motion.base_of(name, index) or name
    shipped = {n for n, _ in _picker_refs() if n in index}
    featured = base in featured_configs(shipped, p)
    own = presets.ui(name, False, p) if name != base else {}
    return {**presets.ui(base, featured, p), **own}


def _robot_configs() -> list:
    """The picker: each robot config with a short summary, its motion controls folded in.

    A motion control of a listed config (:mod:`hiui.robot.motion`) is not listed itself; its
    base lists it under ``motion``. A ``wbc`` config with no listed base stays.
    """
    from hirobot import load_embodiment

    index = _motion_index()
    refs = _picker_refs()
    p = presets.load()
    featured = featured_configs({n for n, _ in refs if n in index}, p)
    out = []
    for short, ref in refs:
        if short not in index:
            continue
        try:
            emb = load_embodiment(ref)
        except Exception as e:  # noqa: BLE001 - list it, say why it does not load
            out.append({"name": short, "error": str(e), "motion": [],
                        "featured": featured.get(short), "default_motion": None,
                        "ui": presets.ui(short, short in featured, p)})
            continue
        kind = getattr(emb.kind, "value", str(emb.kind))
        out.append({
            "name": short, "robot": emb.name, "layers": _layer_types(ref),
            "kind": kind, "group": picker_group(emb.name, kind),
            "dofs": emb.num_dofs, "floating_base": bool(emb.floating_base),
            "cameras": [c.name for c in emb.cameras],
            "end_effectors": [e.name for e in emb.end_effectors],
            **_sim_facts(ref), "missing": _model_missing(ref),
            "motion": [o["id"] for o in index[short]],
            "featured": featured.get(short),
            "default_motion": _default_motion(short, index, p),
            "glyph": presets.glyph(emb.name, p),
            "ui": presets.ui(short, short in featured, p),
        })
    # Featured configs first, in the presets' order (arms, the humanoid, the dog, the toy);
    # the rest as listed.
    order = {n: i for i, n in enumerate(presets.featured_order(p))}
    out.sort(key=lambda c: order.get(c["name"], len(order)))
    return out


def _motion_facts(s: Session) -> Dict[str, Any]:
    """``GET /api/motion`` for the session ``s``."""
    index = _motion_index()
    name = getattr(s, "name", s.config)
    base = motion.base_of(name, index)
    options: List[Dict[str, Any]] = []
    sibling = None
    if base is not None:
        refs = _picker_refs()
        options = [motion.joint_option(motion.joint_names(dict(refs)[base])), *index[base]]
        # A body model that is not installed (RP1's): no option of it can connect.
        missing = _model_missing(dict(refs)[base])
        options = [{**o, "model_missing": missing} for o in options]
        sibling = motion.sibling(base, index, motion.robot_names(refs))
    real = s.mode != "sim"
    return {"base": base, "active": motion.active(name, index), "options": options,
            "sibling": sibling, "switchable": not real, "reason": "real" if real else None,
            "why": ("real robot: motion control switches only in simulation in this version"
                    if real else "")}


#: API paths open without logging in (the login page needs them).
OPEN_PATHS = ("/api/auth/me", "/api/auth/login", "/api/auth/register", "/api/auth/logout")


#: Agent routes an ``agent`` account may not use: they are a person's.
#: ``/api/agent/start`` hands the robot to the agent: a person does that, never the agent itself.
AGENT_DENIED = ("/api/agent/episode/end", "/api/agent/start")


def agent_may(method: str, path: str) -> bool:
    """Whether an account with the ``agent`` role may make this request.

    Reads (GET, the live stream, cameras), the agent API, the e-stop and its own login. Not
    reset, disconnect, connect, motion control, joint targets, walking, skills outside
    agent actions, or user management.
    """
    if path in AGENT_DENIED:
        return False
    if path.startswith("/api/agent/") or path == "/api/estop":
        return True
    if path in OPEN_PATHS:
        return True
    if path.startswith("/api/auth/users"):
        return False
    return method in ("GET", "HEAD")
#: Path prefixes that need a login besides /api/: recorded data and the visualizer.
LOGIN_PREFIXES = ("/api/", "/datasets/", "/viz/")
LOGIN_PATHS = ("/datasets", "/viz")


def create_app(users: Optional[UserStore] = None, session_factory=Session,
               data: Optional[datasets.DataRoot] = None, visualizer=None,
               agent_log_dir: Optional[Path] = None,
               results: Optional[bench.ResultsRoot] = None,
               launcher: Optional[benchrun.Launcher] = None,
               mcp_tokens: Optional[TokenStore] = None,
               mcp_hosts: tuple = ()) -> FastAPI:
    """Build the app. With ``users``, every API call needs a logged-in, approved account.

    ``data`` is the directory of recorded datasets served under ``/datasets``; ``visualizer``
    (a :class:`hiui.data.viz.Visualizer`) is proxied under ``/viz``. Both need a login too.
    ``agent_log_dir`` gets agent mode's action log (one JSON line per action; ``None``: none).
    ``results`` is the directory of hiBench runs the Bench page lists (read-only);
    ``launcher`` starts ``hibench run`` from the page (``None``: the page cannot start runs).
    With ``users``, ``/mcp`` needs an agent account's bearer token from ``mcp_tokens``
    (default: the token file next to the accounts file); ``mcp_hosts`` are the names besides
    this machine's that a ``/mcp`` request's ``Host`` may give (where hiUI listens).
    """
    app = FastAPI(title="hiUI", docs_url="/api/docs", redoc_url=None)
    state: Dict[str, Any] = {"session": None, "agent": None, "bench_agent": None}
    lock = threading.Lock()
    models = model3d.Cache()  # the 3D model of the current session, built on first use

    def session() -> Session:
        s = state["session"]
        if s is None:
            raise HTTPException(409, "no robot connected")
        return s

    def checked(fn):
        try:
            return fn()
        except PermissionError as e:
            raise HTTPException(403, str(e))
        except KeyError as e:
            raise HTTPException(400, str(e))

    def current_user(cookies) -> Optional[dict]:
        return users.user_for(cookies.get(COOKIE)) if users else None

    def needs_login(request: Request) -> bool:
        path = request.url.path
        if not (path.startswith(LOGIN_PREFIXES) or path in LOGIN_PATHS) or path in OPEN_PATHS:
            return False
        # The visualizer's own server reads dataset files without a browser cookie.
        token = getattr(visualizer, "token", None)
        return not (path.startswith("/datasets/") and datasets.token_ok(request, token))

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        path = request.url.path
        if users and needs_login(request):
            user = current_user(request.cookies)
            if user is None:
                return JSONResponse({"detail": "Please log in first", "code": "login_required",
                                     "args": {}}, status_code=401)
            if path.startswith("/api/auth/users") and not user["admin"]:
                return JSONResponse({"detail": "Only admins can manage users",
                                     "code": "admin_only", "args": {}}, status_code=403)
            if user.get("role") == "agent" and not agent_may(request.method, path):
                return JSONResponse({"detail": "An agent account may only use agent actions, "
                                     "the e-stop and read-only requests",
                                     "code": "agent_only", "args": {}}, status_code=403)
            request.state.user = user
        return await call_next(request)

    @app.exception_handler(AuthError)
    async def auth_errors(request: Request, exc: AuthError):
        return JSONResponse({"detail": str(exc), "code": exc.code, "args": exc.params},
                            status_code=exc.status)

    @app.exception_handler(ModelMissing)
    async def model_missing(request: Request, exc: ModelMissing):
        why = str(exc)
        return JSONResponse({"detail": why, "code": "model_missing", "args": {"why": why}},
                            status_code=409)

    @app.exception_handler(Exception)
    async def robot_errors(request: Request, exc: Exception):
        # SafetyError, RobotBusyError, RobotFaultError: say what the robot said.
        return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=500)

    # ------------------------------------------------------------- accounts

    @app.get("/api/auth/me")
    def me(request: Request):
        if users is None:
            return {"required": False, "user": None}
        return {"required": True, "user": current_user(request.cookies),
                "first": not users.has_users}

    @app.post("/api/auth/register")
    def register(req: Credentials):
        if users is None:
            raise HTTPException(404, "this server has no accounts")
        return users.register(req.name, req.password, req.setup_code)

    @app.post("/api/auth/login")
    def login(req: Credentials, request: Request, response: Response):
        if users is None:
            raise HTTPException(404, "this server has no accounts")
        sid = users.login(req.name, req.password)
        # Behind an HTTPS tunnel the app sees plain HTTP; the tunnel says so in a header.
        https = (request.url.scheme == "https"
                 or request.headers.get("x-forwarded-proto") == "https")
        response.set_cookie(COOKIE, sid, max_age=SESSION_TTL, httponly=True,
                            samesite="strict", secure=https)
        return users.user_for(sid)

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response):
        if users is not None:
            users.logout(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/auth/users")
    def list_users():
        return users.users()

    @app.post("/api/auth/users/{name}/approve")
    def approve_user(name: str):
        return users.approve(name)

    @app.post("/api/auth/users/{name}/role")
    def set_role(name: str, req: RoleRequest, request: Request):
        """Make an account an agent (agent actions and reads only) or a user again."""
        return users.set_role(name, req.role, by=request.state.user["name"])

    @app.delete("/api/auth/users/{name}")
    def delete_user(name: str, request: Request):
        users.delete(name, by=request.state.user["name"])
        return {"ok": True}

    # ------------------------------------------------------------- configs / session

    @app.get("/api/configs")
    def configs():
        return _robot_configs()

    def described(s: Session) -> Dict[str, Any]:
        """``GET /api/session`` of a connected ``s``: :meth:`Session.describe` and the
        presets' ``ui`` of its picker config."""
        return {"connected": True, **s.describe(),
                "ui": _session_ui(getattr(s, "name", None) or s.config)}

    @app.get("/api/session")
    def get_session():
        s = state["session"]
        return {"connected": False} if s is None else described(s)

    def reconnect(name: str, mode: str, overrides: Optional[Dict[str, Any]],
                  agent: bool = False) -> Session:
        """Close the session there is and connect to the picker config ``name``.

        A sim config whose model file is not installed is refused first (409
        ``model_missing``, the text the picker shows), not a 500 from deep in MuJoCo,
        and the session there is stays.
        """
        missing = _model_missing(_config_ref(name)) if mode == "sim" else ""
        if missing:
            raise ModelMissing(missing)
        if agent and mode != "sim":
            raise HTTPException(403, agent_mod.SIM_ONLY)
        with lock:
            if state["session"] is not None:
                drop_runner()
                state["session"].close()
                state["session"] = None
            models.drop()
            s = (session_factory(_config_ref(name), mode, overrides, agent=True) if agent
                 else session_factory(_config_ref(name), mode, overrides))
            s.name, s.motion = name, motion.active(name, _motion_index())
            s.start()
            s.locomotion = motion.locomotion(_config_ref(name)) if s.walking else None
            if s.falls_unbalanced():
                s.agent_alternative = _agent_alternative(name)
            state["session"] = s
        return s

    # ------------------------------------------------------------- agent mode

    def drop_runner() -> None:
        r = state.get("agent")
        state["agent"] = None
        if r is not None:
            r.close()

    def runner() -> "agent_mod.AgentRunner":
        """The agent runner of the current session (made on first use)."""
        s = session()
        why = agent_mod.allowed(s)
        if why:
            raise HTTPException(403, why)
        r = state.get("agent")
        if r is None or r.session is not s:
            r = state["agent"] = agent_mod.AgentRunner(s, log_dir=agent_log_dir)
        return r

    @app.post("/api/session")
    def connect(req: ConnectRequest):
        if req.mode not in MODES:
            raise HTTPException(400, f"mode must be one of {MODES}")
        s = reconnect(req.config, req.mode, req.overrides or None, agent=req.agent)
        return described(s)

    @app.get("/api/motion")
    def get_motion():
        """The motion controls of the session's robot and whether the page may switch."""
        return _motion_facts(session())

    @app.post("/api/motion")
    def set_motion(req: MotionRequest):
        """Reconnect to the base config (``"none"``) or one of its motion controls, in sim."""
        s = session()
        facts = _motion_facts(s)
        if not facts["switchable"]:
            raise HTTPException(403, facts["why"])
        if req.id not in [o["id"] for o in facts["options"]]:
            raise HTTPException(400, f"{facts['base']!r} has no motion control {req.id!r}")
        target = facts["base"] if req.id == motion.NONE else req.id
        s = reconnect(target, s.mode, s.overrides)
        return described(s)

    @app.delete("/api/session")
    def disconnect():
        with lock:
            drop_runner()
            s, state["session"] = state["session"], None
            models.drop()
        if s is not None:
            s.close()
        return {"connected": False}

    # ------------------------------------------------------------- commands

    def person() -> Any:
        """The session, for a person's command: when the agent holds the robot, a person takes
        it over first (its action ends taken_over), so the command does not go in under the
        agent's lease. Agent accounts never get here (agent_may)."""
        s = session()
        if s.agent_control:
            checked(s.take_over)
            r = state.get("agent")
            if r is not None:
                r.interrupt(agent_mod.TAKEN_OVER)
        return s

    @app.post("/api/claim")
    def claim():
        checked(lambda: session().claim())
        return {"control": True}

    @app.post("/api/release")
    def release():
        s = session()
        if s.agent_control:
            # The lease button while the agent holds the robot: a takeover, never a silent
            # release of the agent's lease.
            raise HTTPException(409, "the agent holds the robot: take over first")
        s.release()
        return {"control": False}

    @app.post("/api/targets")
    def targets(req: TargetsRequest):
        s = person()
        checked(lambda: s.set_targets(req.targets))
        return {"ok": True}

    @app.post("/api/velocity")
    def velocity(req: VelocityRequest):
        """Walk a whole-body-controlled robot; the page repeats it while a key is held."""
        s = person()
        checked(lambda: s.set_velocity(req.velocity))
        return {"ok": True}

    @app.post("/api/gripper")
    def gripper(req: GripperRequest):
        """A person opens or closes a gripper or a whole hand (``Session.set_gripper``)."""
        s = person()
        known = set(s.snapshot().get("gripper") or {})
        unknown = [e for e in req.openings if e not in known]
        if unknown:
            raise HTTPException(400, f"no gripper reading for {', '.join(unknown)}")
        for ee, v in req.openings.items():
            checked(lambda: s.set_gripper(ee, v))
        return {"ok": True}

    @app.post("/api/joint_velocity")
    def joint_velocity(req: JointVelocityRequest):
        """Spin a velocity-driven joint (a wheel) in joint control; 0 or silence stops it."""
        s = person()
        checked(lambda: s.set_joint_velocity(req.velocities))
        return {"ok": True}

    @app.post("/api/align")
    def align():
        s = person()
        checked(s.align)
        return {"ok": True}

    @app.post("/api/hold")
    def hold():
        s = person()
        checked(s.hold)
        return {"ok": True}

    @app.post("/api/reset")
    def reset():
        checked(lambda: session().reset())
        return {"ok": True}

    # The agent panel drives a hiBench episode instead of the connected robot while a run started
    # here with the hiui_agent policy is going (hiui.agent.bench), and shows that run once it
    # has ended until a robot is connected.

    def bench_runner() -> Optional[benchagent.BenchAgentRunner]:
        if launcher is None:
            return None
        ln = launcher.agent_link()
        r = state.get("bench_agent")
        if ln is None:
            return None
        if r is None or r.run_id != ln["run"]:
            if r is not None:
                r.close()
            state["bench_agent"] = r = None
            if not ln["going"]:
                return None
            run_id = ln["run"]

            def going() -> bool:
                cur = launcher.agent_link()
                return bool(cur and cur["run"] == run_id and cur["going"])
            r = state["bench_agent"] = benchagent.BenchAgentRunner(
                run_id, Path(ln["link"]), ln["token"], going, log_dir=agent_log_dir,
                track=ln.get("track") or "standard")
        return r

    def bench_active() -> Optional[benchagent.BenchAgentRunner]:
        r = bench_runner()
        if r is None or not r.seen:
            return None
        return r if r.going or state["session"] is None else None

    def is_agent_account(request: Request) -> bool:
        user = getattr(request.state, "user", None)
        return bool(user and user.get("role") == "agent")

    @app.post("/api/estop")
    def estop():
        s, b = state["session"], bench_active()
        if s is None and b is None:
            raise HTTPException(409, "no robot connected")
        if s is not None:
            s.estop()
            r = state.get("agent")
            if r is not None:
                r.interrupt(agent_mod.ESTOPPED)
        if b is not None:
            b.interrupt(agent_mod.ESTOPPED)
        return {"estopped": True}

    @app.post("/api/takeover")
    def takeover():
        """A person takes the robot back from the agent (``Priority.TAKEOVER``).

        One source, the one the agent panel shows (``/api/agent/state``): the hiBench episode
        while one is driven from here, else the connected robot. The lease first, then the
        running action is ended: a takeover that fails (a view-only session) leaves the agent
        as it was."""
        b = bench_active()
        if b is not None:
            b.interrupt(agent_mod.TAKEN_OVER)
            return {"control": True}
        s = session()
        checked(s.take_over)
        r = state.get("agent")
        if r is not None:
            r.interrupt(agent_mod.TAKEN_OVER)
        return {"control": True}

    @app.get("/api/agent/state")
    def agent_state():
        """Everything the agent panel shows, in one call (it polls this)."""
        b = bench_active()
        if b is not None:
            st = b.page_state()
            # The run's monitor cameras (agent_observe's image is the first one's frame).
            live = getattr(app.state, "bench_live", None)
            snap = (live.snapshot() if live is not None else None) or {}
            cams = [str(c["name"]) for c in snap.get("cameras") or [] if c.get("name")]
            st["camera"], st["cameras"] = (cams[0] if cams else None), cams
            return st
        return {"source": "robot", **agent_mod.page_state(session(), state.get("agent"))}

    @app.post("/api/agent/start")
    def agent_start(request: Request):
        """Hand the robot to the agent (sim only); a person takes it back with /api/takeover."""
        b = bench_active()
        if b is not None:
            if is_agent_account(request):
                raise HTTPException(403, "a person must hand the robot back to the agent")
            if b.estopped:
                raise HTTPException(403, "e-stopped: the agent may not act until this "
                                         "evaluation ends")
            b.hand_back()
            return b.page_state()
        r = runner()
        if r.session.estopped:
            raise HTTPException(403, "e-stopped: reset the robot first, then hand it back")
        checked(r.session.claim_agent)
        return {"source": "robot", **agent_mod.page_state(r.session, r)}

    @app.post("/api/agent/episode/end")
    def agent_episode_end():
        """A person ends the hiBench episode the agent drives (no verdict). Not agents."""
        b = bench_active()
        if b is None or not b.going:
            raise HTTPException(409, "no hiBench episode is driven from the agent panel")
        if not b.end_episode():
            raise HTTPException(409, "no episode is open")
        return b.page_state()

    @app.post("/api/agent/actions")
    def agent_action(req: AgentActionRequest):
        b = bench_active()
        r = b if b is not None else runner()
        try:
            a = r.submit(req.kind, req.args)
        except agent_mod.Busy as e:
            raise HTTPException(409, str(e))
        except agent_mod.Refused as e:
            raise HTTPException(403, str(e))
        return a.as_dict()

    @app.get("/api/agent/actions/{action_id}")
    def agent_get(action_id: int):
        b = bench_active()
        r = b if b is not None else state.get("agent")
        a = None if r is None else r.get(action_id)
        if a is None:
            raise HTTPException(404, f"no agent action #{action_id}")
        return a.as_dict()

    @app.post("/api/agent/stop")
    def agent_stop():
        """Stop the running agent action (it ends "stopped") and hold."""
        b = bench_active()
        r = b if b is not None else runner()
        a = r.stop()
        return {"stopped": None if a is None else a.id}

    # ------------------------------------------------------------- MCP (hiui.agent.mcp)
    # The agent actions above as MCP tools at POST /mcp, for a tool-calling agent (hiAgent).
    # Same runner as the panel. Host must name this machine (or mcp_hosts) and a browser's
    # Origin must be this server's own (DNS rebinding, cross-site pages). With accounts on,
    # each request needs an agent account's token (Authorization: Bearer); the tools reach
    # only what that account reaches through /api/agent (agent_may).

    def mcp_state() -> Dict[str, Any]:
        return agent_state()

    def mcp_runner():
        b = bench_active()
        return b if b is not None else runner()

    def mcp_current():
        b = bench_active()
        return b if b is not None else state.get("agent")

    def mcp_image(st: Dict[str, Any], cam: str) -> Optional[Tuple[str, bytes]]:
        """``cam`` (one of ``st["cameras"]``) as a JPEG: on a hiBench episode the run's
        monitor frame, else the robot camera's latest picture."""
        if st.get("source") == "bench":
            live = getattr(app.state, "bench_live", None)
            jpeg = live.frame(cam) if live is not None else None
            return (cam, jpeg) if jpeg is not None else None
        s = state["session"]
        if st.get("source") != "robot" or s is None or not cam:
            return None
        img = s.latest_image(cam)
        if img is None:
            return None
        try:
            import cv2
        except ImportError:
            return None
        if img.shape[1] > CAMERA_WIDTH:
            h = round(img.shape[0] * CAMERA_WIDTH / img.shape[1])
            img = cv2.resize(img, (CAMERA_WIDTH, h), interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", img[..., ::-1], [cv2.IMWRITE_JPEG_QUALITY, 80])
        return (cam, jpg.tobytes()) if ok else None

    from hiui import __version__ as hiui_version

    mcp_server = mcp_mod.McpServer(mcp_mod.Tools(mcp_mod.Backend(
        state=mcp_state, runner=mcp_runner, current=mcp_current, image=mcp_image)),
        hiui_version)
    app.state.mcp = mcp_server

    tokens = (mcp_tokens if mcp_tokens is not None
              else TokenStore(tokens_path(users.path)) if users is not None else None)
    app.state.mcp_tokens = tokens

    def mcp_owner(request: Request):
        """``(owner, None)`` for a request /mcp answers, or ``(None, the refusal)``."""
        host = request.headers.get("host")
        if not (mcp_mod.local_host(host, mcp_hosts)
                and mcp_mod.same_origin(request.headers.get("origin"), host,
                                        request.url.scheme)):
            return None, JSONResponse(
                {"detail": "MCP answers requests to this server's own address only (Host), "
                           "and not to other web pages (Origin)",
                 "code": "mcp_origin", "args": {}}, status_code=403)
        if users is None:
            return "", None
        # The same answer for no token, a wrong one and a revoked one.
        user = tokens.user_for(users, mcp_mod.bearer(request.headers.get("authorization")))
        if user is None:
            return None, JSONResponse(
                {"detail": "MCP on this server needs an agent account's token: "
                           "Authorization: Bearer <token> (an admin issues one with "
                           "`hiui token issue <account>`)",
                 "code": "mcp_token", "args": {}}, status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="hiui-mcp"'})
        return user["name"], None

    @app.post("/mcp")
    async def mcp_post(request: Request):
        owner, refused = mcp_owner(request)
        if refused is not None:
            return refused
        body = await request.body()
        if len(body) > mcp_mod.BODY_MAX:
            return JSONResponse(mcp_mod._rpc_error(None, -32600, "request too large"),
                                status_code=413)
        try:
            msg = json.loads(body)
        except ValueError:
            return JSONResponse(mcp_mod._rpc_error(None, -32700, "not JSON"), status_code=400)
        status, reply, new_sid = await run_in_threadpool(
            mcp_server.post, msg, request.headers.get("mcp-session-id"), owner)
        if reply is None:
            return Response(status_code=status)
        headers = {"Mcp-Session-Id": new_sid} if new_sid else None
        return JSONResponse(reply, status_code=status, headers=headers)

    @app.get("/mcp")
    def mcp_get(request: Request):
        """No server-sent stream: every reply comes with its request."""
        _, refused = mcp_owner(request)
        return refused or Response(status_code=405, headers={"Allow": "POST, DELETE"})

    @app.delete("/mcp")
    def mcp_delete(request: Request):
        owner, refused = mcp_owner(request)
        if refused is not None:
            return refused
        ended = mcp_server.end(request.headers.get("mcp-session-id"), owner)
        return Response(status_code=200 if ended else 404)

    @app.post("/api/skills/{name}")
    def run_skill(name: str, req: SkillRequest):
        s = person()
        checked(s._need_control)
        result = s.run_on_loop(lambda: s.lease.run_robot_skill(name, req.args or None),
                               timeout=120.0)
        dump = getattr(result, "model_dump", None)
        return {"result": dump() if dump else result}

    @app.delete("/api/skills")
    def stop_skill():
        session().robot.stop_robot_skill()
        return {"ok": True}

    @app.get("/api/events")
    def events(since: int = 0):
        return session().events(since)

    @app.get("/api/status")
    def status():
        """The same JSON as the WebSocket's ``status`` message, without ``events``."""
        return session().status()

    # ------------------------------------------------------------- live data

    @app.websocket("/api/stream")
    async def stream(ws: WebSocket):
        if users and current_user(ws.cookies) is None:
            await ws.close(code=4401)
            return
        await ws.accept()
        n = 0
        seen_events = 0
        # Camera frames go on this socket too, as binary messages, for the views the page
        # asks for ({"type": "cameras", "views": [...]}): a browser keeps only about six
        # HTTP/1.1 connections per host, so one MJPEG stream per view could leave none for
        # the page's other requests (the 3D model's three.js waited behind six cameras).
        lock = asyncio.Lock()  # one send at a time from the two loops
        views: List[str] = []

        async def send_json(msg):
            async with lock:
                await ws.send_json(msg)

        async def receive():
            nonlocal views
            while True:
                m = await ws.receive()
                if m["type"] == "websocket.disconnect":
                    raise WebSocketDisconnect(m.get("code", 1000))
                try:
                    msg = json.loads(m.get("text") or "")
                except ValueError:
                    continue  # not JSON (or binary): ignored
                if isinstance(msg, dict) and msg.get("type") == "cameras":
                    want = msg.get("views")
                    if isinstance(want, list):
                        # The name goes before each frame behind a one-byte length.
                        views = [v for v in want
                                 if isinstance(v, str) and 0 < len(v.encode()) <= 255]
                        views = list(dict.fromkeys(views))[:CAMERA_VIEWS_MAX]

        async def cameras():
            sent: Dict[str, Any] = {}  # view -> the last image sent, to skip repeats
            shown = None
            while True:
                t0 = asyncio.get_running_loop().time()
                s = state["session"]
                if s is not shown:
                    sent, shown = {}, s
                for view in list(views) if s is not None else ():
                    img = camera_frame(s, view)
                    if img is None or sent.get(view) is img:
                        continue
                    sent[view] = img
                    try:
                        jpg = await run_in_threadpool(camera_jpeg, view, img)
                    except Exception as e:  # an image OpenCV cannot encode: skip it
                        logger.debug("camera %s: no JPEG (%s)", view, e)
                        continue
                    if jpg is not None:
                        name = view.encode()
                        async with lock:
                            await ws.send_bytes(bytes([len(name)]) + name + jpg)
                wait = 1.0 / CAMERA_HZ - (asyncio.get_running_loop().time() - t0)
                await asyncio.sleep(max(wait, 0.0))

        tasks = [asyncio.ensure_future(receive()), asyncio.ensure_future(cameras())]
        try:
            while True:
                for task in tasks:
                    if task.done():  # the page went away (receive), or a send failed
                        task.result()
                        raise WebSocketDisconnect(1006)
                status_tick = n % int(STREAM_HZ / STATUS_HZ) == 0
                if status_tick and users and current_user(ws.cookies) is None:
                    await ws.close(code=4401)  # logged out, or an admin removed the account
                    raise WebSocketDisconnect(4401)
                s = state["session"]
                if s is None:
                    await send_json({"type": "idle"})
                else:
                    await send_json({"type": "obs", **s.snapshot()})
                    if status_tick:
                        ev = s.events(seen_events)
                        seen_events += len(ev)
                        await send_json({"type": "status", **s.status(), "events": ev})
                n += 1
                await asyncio.sleep(1.0 / STREAM_HZ)
        except (WebSocketDisconnect, RuntimeError):
            # The page went away: give the lease back and keep the robot still.
            s = state["session"]
            if s is not None and s.has_control and s.mode != "sim":
                s.release()
        finally:
            for task in tasks:
                task.cancel()

    @app.get("/api/cameras/{name}.mjpg")
    def camera(name: str):
        """The camera's images as MJPEG; 204 when it has never given one in this session."""
        s = session()
        if not s.camera_seen(name):
            return Response(status_code=204)
        try:
            import cv2  # noqa: F401  (only whether it is installed)
        except ImportError:
            raise HTTPException(501, "camera view needs opencv-python (pip install 'hiui[camera]')")
        return mjpeg(s, name)

    def mjpeg(s: Session, view: str, **colour) -> StreamingResponse:
        """``view``'s frames as MJPEG until the session changes. The page itself takes them
        from the WebSocket (one connection for all views); this is for other clients."""
        def frames():
            import time
            while state["session"] is s:
                img = camera_frame(s, view)
                jpg = None if img is None else camera_jpeg(view, img, **colour)
                if jpg is not None:
                    yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"
                time.sleep(1 / CAMERA_HZ)
        return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame")

    def depth_range(near: float, far: float):
        if not (0 <= near < far <= depth_mod.INVALID_AT):
            raise HTTPException(400, f"depth range needs 0 <= near < far <= "
                                     f"{depth_mod.INVALID_AT:g} m, got {near:g}..{far:g}")
        return near, far

    @app.get("/api/cameras/{name}/depth.mjpg")
    def camera_depth(name: str, near: float = depth_mod.NEAR, far: float = depth_mod.FAR):
        """The camera's depth in false colour as MJPEG: ``near`` m and nearer blue, ``far`` m
        and farther red, no reading black. 204 when it has never given a depth image."""
        near, far = depth_range(near, far)
        s = session()
        if not s.depth_seen(name):
            return Response(status_code=204)
        try:
            import cv2  # noqa: F401  (only whether it is installed)
        except ImportError:
            raise HTTPException(501, "camera view needs opencv-python (pip install 'hiui[camera]')")
        return mjpeg(s, "depth:" + name, near=near, far=far)

    @app.get("/api/cameras/{name}/depth")
    def camera_depth_stats(name: str):
        """The latest depth image's nearest and farthest reading (m), the share of pixels with
        a reading, and the colour scale's default ends. 404 for a camera with no depth image."""
        s = session()
        if not s.depth_seen(name):
            raise HTTPException(404, f"camera {name!r} has given no depth image")
        return {**depth_mod.stats(s.latest_depth(name)),
                "near": depth_mod.NEAR, "far": depth_mod.FAR}

    # ------------------------------------------------------------- 3D model (read-only)
    # hiUI's own MuJoCo model of the body, for drawing only: it never touches the robot.
    # Poses come from the session's latest snapshot, so no robot call leaves its thread.

    def model_of(s: Session) -> model3d.Model:
        m = models.get(s)
        if isinstance(m, model3d.Unavailable):
            raise HTTPException(404, f"no 3D model: {m.reason}")
        return m

    # With no robot connected and a hiBench episode driven from here, the 3D view is the
    # episode's whole world (the monitor's ``scene``), compiled once per scene. It shows where
    # every object is, which no camera gives the evaluated agent: people only, never an
    # account with the agent role (nor hiUI's MCP tools, which never read it).
    bench_scene: Dict[str, Any] = {"n": None, "run": None, "model": None}
    bench_scene_lock = threading.Lock()

    def scene_of(request: Request) -> Optional[Union[model3d.Model, model3d.Unavailable]]:
        """The episode's world when the 3D view shows it (no session, a hiBench episode), else
        ``None``; 403 for an agent account."""
        if state["session"] is not None or bench_active() is None:
            return None
        if is_agent_account(request):
            raise HTTPException(403, "the 3D view of a benchmark episode is for people only")
        live = getattr(app.state, "bench_live", None)
        sc = live.scene() if live is not None else None
        if sc is None:
            return model3d.Unavailable("no_scene", "")
        run = (launcher.status().get("run") or {}).get("id") if launcher is not None else None
        with bench_scene_lock:
            if bench_scene["n"] != sc["n"] or bench_scene["run"] != run:
                m = model3d.scene(sc["xml"])
                if isinstance(m, model3d.Unavailable):
                    logger.warning("no 3D scene for the hiBench episode (%s): %s", m.reason,
                                   m.detail or "-")
                bench_scene.update(n=sc["n"], run=run, model=m)
            return bench_scene["model"]

    def drawn(request: Request) -> model3d.Model:
        """The model the 3D view draws now (the episode's world, else the robot's)."""
        m = scene_of(request)
        if m is None:
            return model_of(session())
        if isinstance(m, model3d.Unavailable):
            raise HTTPException(404, f"no 3D model: {m.reason}")
        return m

    @app.get("/api/model")
    def model_info(request: Request):
        m = scene_of(request)
        scene = m is not None
        if m is None:
            m = models.get(session())
        # "scene": the episode's world (the robot and everything around it), not the robot's.
        return {**m.describe(), "scene": True} if scene else m.describe()

    @app.get("/api/model/mesh/{i}")
    def model_mesh(i: int, request: Request, k: str = ""):
        """Mesh ``i``: ``<u4 nvert, <u4 nface``, float32 vertices, uint32 faces.

        ``k`` is the model's key from ``/api/model``; the browser caches by URL, so a
        mesh asked for under another model's key is refused rather than cached wrong.
        """
        m = drawn(request)
        if k and k != m.key:
            raise HTTPException(409, "the robot's model changed; reload /api/model")
        if not 0 <= i < m.describe()["meshes"]:
            raise HTTPException(404, f"no mesh {i}")
        etag = f'"{m.key}-{i}"'
        headers = {"Cache-Control": "private, max-age=86400", "ETag": etag,
                   "Vary": "Accept-Encoding"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        gz = "gzip" in request.headers.get("accept-encoding", "")
        if gz:
            headers["Content-Encoding"] = "gzip"
        return Response(m.mesh(i, compressed=gz), media_type="application/octet-stream",
                        headers=headers)

    @app.get("/api/model/pose")
    def model_pose(request: Request):
        m = scene_of(request)
        if isinstance(m, model3d.Unavailable):
            raise HTTPException(404, f"no 3D model: {m.reason}")
        if m is not None:
            live = getattr(app.state, "bench_live", None)
            pose = m.pose_qpos(live.scene_qpos() if live is not None else None)
            return {"key": m.key, "t": time.time(),
                    "pose": [[round(float(v), 5) for v in row] for row in pose]}
        s = session()
        m = model_of(s)
        snap = s.snapshot()
        pose = m.pose(snap.get("joint_pos"), model3d.quat_from_rpy(snap.get("base_rpy")),
                      snap.get("base_position"))
        return {"key": m.key, "t": snap["t"],
                "pose": [[round(float(v), 5) for v in row] for row in pose]}

    # ------------------------------------------------------------- recorded data
    # Read-only: the files of each dataset under the data root, and the visualizer.

    datasets.register(app, data, lambda: getattr(visualizer, "url", None))
    viz.register(app, visualizer)
    bench.register(app, results)
    benchrun.register(app, launcher, users is not None)
    benchcatalog.register(app, launcher, users is not None)   # the picker's benchmark section
    # The live view of the run started here, through its monitor socket (when hibench has one).
    live = benchlive.Watcher(lambda: launcher.status()["run"]) if launcher is not None else None
    if live is not None:
        launcher.on_start = live.client   # follow a run from its start, page open or not
    benchlive.register(app, live)
    app.state.bench_live = live

    # ------------------------------------------------------------- UI

    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():  # browsers ask for it without reading the page
        return FileResponse(WEB / "img" / "favicon-32.png", media_type="image/png")

    app.state.sessions = state
    return app
