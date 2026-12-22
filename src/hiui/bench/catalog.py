"""The robot picker's benchmark section: one card per supported hiBench suite (a robot in a
scene), a task to pick, and one episode of it started for the agent panel.

What a suite is comes from hiBench, never from importing it:

- ``hibench describe <suite> [-o key=value] --json`` (hiBench branch ``feat/describe-json``,
  schema 1): the robot, the simulator, the tasks with their trials, whether it is ready on this
  machine (and with which python), how to run one episode and the option that picks a variant.
  Read by :func:`parse_describe`; a value it cannot read is ``None``.
- Until a hibench with ``describe`` is installed, :data:`STATIC` (temporary) gives the robot and
  simulator, ``hibench tasks <suite>`` gives the tasks (:func:`parse_tasks`) and the setup check
  (:func:`hiui.bench.run.read_suites`) gives readiness. A suite with no setup check counts as not
  ready: hiUI cannot tell which environment runs it.

One episode is ``hibench run <suite> --tasks <task> --trials 1`` (trial 0) with the ``hiui_agent``
policy (``examples/benchmark/hibench_policy.py``), started through :class:`Launcher`, so the run,
its live view and the agent panel are those of a run started from the Bench page. A suite whose
describe gives ``one_episode`` with ``{trial}`` lets the page pick any trial.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from hiui import presets
from hiui.agent.bench import EE_SPEED, GRIPPER_S, LATENT_MODES
from hiui.bench.run import (
    CHECK_TIMEOUT, NAME_RE, OPTION_KEY_RE, LaunchError, Launcher, _run_text, request_denied,
)

#: The suites the benchmark section shows, in this order.
SUITES = ("libero", "robodojo", "locomanilab")
#: Names a person may use for a suite (the user's "robojudo" is RoboDojo).
ALIASES = {"robojudo": "robodojo"}
#: The ``describe`` JSON this parser reads.
DESCRIBE_SCHEMA = 1
#: The hibench track the benchmark section's episodes run on when hibench has it (``--track``):
#: the same tasks, seeds and success check as a VLA run, its own step budgets, and its own
#: results (the track is in the run spec, so they never pool with VLA runs).
AGENT_TRACK = "agent"
#: Benchmark options an agent episode of a suite asks for, with the action mode each one must
#: bring (``-o key=value`` on describe and run). RoboDojo's ``cartesian=true`` (hiBench, asked
#: 2026-12-21) adds cartesian actions and ``move_to_pose`` for the panel's arm buttons. A run
#: gets an option only when describe with it reports that mode: a hibench without the option
#: describes the suite as before, and its runs stay without it.
AGENT_OPTIONS: Dict[str, Dict[str, Tuple[str, str]]] = {
    "robodojo": {"cartesian": ("true", "cartesian")},
}
#: Seconds a suite's description (tasks, readiness) is reused.
TTL = 300.0
#: The policy file the episodes run (an absolute ``path:Class``; see :func:`agent_policy`).
POLICY_FILE = Path(__file__).resolve().parents[3] / "examples" / "benchmark" / "hibench_policy.py"
POLICY_CLASS = "HiUiAgentPolicy"
TEXT_MAX = 300
VALUE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
#: The action modes the agent panel has buttons for (hiui.agent.bench: arm, base, joints).
#: A variant whose robot takes none of these (SONIC's motion_latent, HEFT's motion_clip) can
#: run, but the panel can only hold and finish: the dialog says so and picks another one.
PANEL_MODES = ("cartesian_delta", "cartesian", "base_velocity", "position")

# For a hibench without describe (before hiBench ebc67e1): what describe reports, from its
# output at ebc67e1 (tests/data/describe_*.json). ``variant_modes``: the robot's action modes
# for each variant whose robot differs (``changes_tasks`` false).
STATIC: Dict[str, Dict[str, Any]] = {
    "libero": {
        "title": "LIBERO",
        "robot": {"name": "libero-panda", "kind": "arm", "dofs": 7, "end_effectors": ["eef"],
                  "cameras": ["agentview", "wrist"],
                  "action_modes": ["cartesian_delta", "cartesian"]},
        "simulator": "robosuite",
        "variants": {"option": "suite", "default": "libero_spatial", "changes_tasks": True,
                     "values": ["libero_spatial", "libero_object", "libero_goal", "libero_10",
                                "libero_90"]},
    },
    "robodojo": {
        "title": "RoboDojo",
        "robot": {"name": "robodojo-dual-x5", "kind": "arm", "dofs": 12,
                  "end_effectors": ["left", "right"],
                  "cameras": ["cam_head", "cam_left_wrist", "cam_right_wrist"],
                  "action_modes": ["position"]},
        "simulator": "isaacsim",
        "variants": None,
    },
    "locomanilab": {
        "title": "LocoManiLab",
        "robot": {"name": "locomanilab-g1-sonic", "kind": "humanoid", "dofs": 43,
                  "end_effectors": [], "cameras": ["ego_view"],
                  "action_modes": ["motion_latent"]},
        "simulator": "robosuite",
        "variants": {"option": "wbc", "default": "sonic", "changes_tasks": False,
                     "values": ["sonic", "heft", "amo"]},
        "variant_modes": {"sonic": ["motion_latent"], "heft": ["motion_clip"],
                          "amo": ["base_velocity", "position"]},
    },
}


def panel_note(modes: List[str]) -> str:
    """``""`` when the agent panel has buttons for one of ``modes``, else an i18n key for why
    it has none (the agent page's own: ``agent.bench_note.latent`` / ``.none``). An empty list
    (a describe without action modes) is not judged."""
    if not modes or any(m in PANEL_MODES for m in modes):
        return ""
    if any(m in LATENT_MODES for m in modes):
        return "agent.bench_note.latent"
    return "agent.bench_note.none"

# hibench tasks: "   0  name   trials=50  max_steps=220   instruction"
_TASK_LINE = re.compile(r"^\s*(\d+)\s+(\S+)\s+trials=(\d+)\s+max_steps=(\d+)\s*(.*)$")


def canonical(suite: Any) -> Optional[str]:
    """The suite id for ``suite`` (an alias resolved), or ``None`` when the tab has no such suite."""
    if not isinstance(suite, str):
        return None
    s = ALIASES.get(suite.strip().lower(), suite.strip().lower())
    return s if s in SUITES else None


def agent_policy() -> Optional[str]:
    """``<abs path>/hibench_policy.py:HiUiAgentPolicy``, or ``None`` when the file is not there
    (hiUI installed without its checkout)."""
    return f"{POLICY_FILE}:{POLICY_CLASS}" if POLICY_FILE.is_file() else None


def policy_options() -> Dict[str, Any]:
    """The hiui_agent policy's ``-p`` options for a run started here: how fast this hiUI
    moves the arm (m/s) and how long a gripper action is (s). The policy only records them;
    being options of the policy, they are in the run spec, so runs at other speeds never pool."""
    return {"ee_speed": EE_SPEED, "gripper_s": GRIPPER_S}


def _cut(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = str(v)
    return s if len(s) <= TEXT_MAX else s[:TEXT_MAX - 1] + "…"


def _int(v: Any) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _names(v: Any) -> List[str]:
    """A list of names: strings, or objects with ``name``; anything else is dropped."""
    out = []
    for x in v if isinstance(v, list) else []:
        n = x.get("name") if isinstance(x, dict) else x
        if isinstance(n, str):
            out.append(_cut(n))
    return out


def parse_tasks(text: str) -> List[Dict[str, Any]]:
    """``hibench tasks`` output -> ``[{id, name, instruction, trials, max_steps}]``."""
    out = []
    for line in (text or "").splitlines():
        m = _TASK_LINE.match(line)
        if m:
            out.append({"id": int(m.group(1)), "name": _cut(m.group(2)),
                        "instruction": _cut(m.group(5).strip()), "trials": int(m.group(3)),
                        "max_steps": int(m.group(4))})
    return out


def _variants(v: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(v, dict) or not isinstance(v.get("option"), str):
        return None
    if not OPTION_KEY_RE.match(v["option"]):
        return None
    values = [x for x in v.get("values") or [] if isinstance(x, str) and VALUE_RE.match(x)]
    if not values:
        return None
    default = v.get("default") if v.get("default") in values else values[0]
    current = v.get("current") if v.get("current") in values else default
    # changes_tasks false (LocoManiLab's wbc): the same tasks, another robot. Unknown: reload.
    return {"option": v["option"], "values": values, "default": default, "current": current,
            "changes_tasks": v.get("changes_tasks") is not False}


def _variant_modes(v: Any, values: List[str]) -> Optional[Dict[str, List[str]]]:
    """``variants.robots`` (hiBench 4d5f428: ``{value: robot or null}``, the shape of ``robot``)
    -> each value's action modes, or ``None`` when it does not give a robot for every value."""
    robots = v.get("robots") if isinstance(v, dict) else None
    if not isinstance(robots, dict) or not values:
        return None
    out = {}
    for x in values:
        r = robots.get(x)
        if not isinstance(r, dict):
            return None
        out[x] = [m for m in r.get("action_modes") or [] if isinstance(m, str) and VALUE_RE.match(m)]
    return out


def parse_describe(data: Any, suite: str) -> Optional[Dict[str, Any]]:
    """One suite out of ``hibench describe --json`` (schema :data:`DESCRIBE_SCHEMA`), or ``None``
    when it is not that schema or has no such suite. Accepts one suite's object or
    ``{"schema", "suites": [...]}`` (``--all``)."""
    if not isinstance(data, dict) or data.get("schema") != DESCRIBE_SCHEMA:
        return None
    d = data
    if isinstance(data.get("suites"), list):
        d = next((x for x in data["suites"] if isinstance(x, dict)
                  and (x.get("suite") or x.get("name")) == suite), None)
        if d is None:
            return None
    elif (d.get("suite") or d.get("name")) not in (suite, None):
        return None
    robot = d.get("robot") if isinstance(d.get("robot"), dict) else {}
    trials = d.get("trials")
    tasks = []
    for t in d.get("tasks") if isinstance(d.get("tasks"), list) else []:
        if not isinstance(t, dict) or _int(t.get("id")) is None:
            continue
        n = _int(t.get("trials"))
        if n is None and isinstance(trials, dict):
            n = _int(trials.get(str(t["id"])))
        if n is None:
            n = _int(trials)
        tasks.append({"id": t["id"], "name": _cut(t.get("name")),
                      "instruction": _cut(t.get("instruction")), "trials": n,
                      "max_steps": _int(t.get("max_steps")),
                      # hiBench 8f2592a: True on disk, False missing, None not checked.
                      "assets": t.get("assets") if isinstance(t.get("assets"), bool) else None})
    ready = d.get("ready") if isinstance(d.get("ready"), dict) else {}
    python = ready.get("python")
    one = d.get("one_episode")
    one = [str(x) for x in one] if isinstance(one, list) and all(
        isinstance(x, (str, int)) for x in one) else None
    modes = [m for m in robot.get("action_modes") or [] if isinstance(m, str) and VALUE_RE.match(m)]
    variants = _variants(d.get("variants"))
    tracks = d.get("tracks") if isinstance(d.get("tracks"), dict) else {}
    # The agent track when this describe is one (hibench feat/agent-track: ``track`` and
    # ``tracks``); else the standard (VLA) step budgets, as a hibench without tracks gives.
    track = AGENT_TRACK if d.get("track") == AGENT_TRACK and AGENT_TRACK in tracks else "standard"
    factor = tracks.get(track) if isinstance(tracks.get(track), dict) else {}
    return {
        "robot": {"name": _cut(robot.get("name")), "kind": _cut(robot.get("kind")),
                  "dofs": _int(robot.get("dofs")), "end_effectors": _names(robot.get("end_effectors")),
                  "cameras": _names(robot.get("cameras")), "action_modes": modes},
        "simulator": _cut(d.get("simulator")),
        "tasks": tasks,
        "ready": ready.get("ok") is True,
        "why": _cut(ready.get("reason")) or "",
        "env": _cut(ready.get("env")),
        "python": python if isinstance(python, str) and Path(python).is_file() else None,
        "one_episode": one,
        "variants": variants,
        # Each variant's action modes from this one call, when describe gives them.
        "variant_modes": _variant_modes(d.get("variants"), variants["values"]) if variants else None,
        "track": track,
        "step_factor": _int(factor.get("step_factor")) if track != "standard" else 1,
        "source": "describe",
    }


def episode_args(one: Optional[List[str]], task: int, trial: int) -> Optional[List[str]]:
    """The ``hibench run`` arguments for one episode: ``one_episode`` with ``{task}`` and
    ``{trial}`` filled in, or ``--tasks <task> --trials 1`` (trial 0 only, else ``None``)."""
    if one:
        if trial and not any("{trial}" in a for a in one):
            return None
        return [a.replace("{task}", str(task)).replace("{trial}", str(trial)) for a in one]
    return None if trial else ["--tasks", str(task), "--trials", "1"]


class Catalog:
    """The benchmark section's suites, read from hibench through ``launcher`` and cached."""

    def __init__(self, launcher: Launcher) -> None:
        self.launcher = launcher
        self._lock = threading.Lock()
        self._cache: Dict[Tuple[str, Optional[str]], Tuple[float, Dict[str, Any]]] = {}
        self._has_describe: Dict[str, bool] = {}
        self._has_tracks: Dict[str, bool] = {}   # False: describe refused --track

    def _hibench(self) -> str:
        """The hibench the launcher runs, without its setup check of every suite."""
        hibench = self.launcher.hibench()
        if hibench is None:
            raise LaunchError(409, "bench_unavailable",
                              "hibench is not installed: put it on PATH or set HIUI_HIBENCH")
        return hibench

    def _describe_ok(self, hibench: str) -> bool:
        if hibench not in self._has_describe:
            r = _run_text([hibench, "--help"], CHECK_TIMEOUT)
            self._has_describe[hibench] = bool(r and re.search(r"\bdescribe\b", r.stdout or ""))
        return self._has_describe[hibench]

    def _describe(self, argv: List[str], suite: str, track: Optional[str],
                  hibench: str) -> Optional[Dict[str, Any]]:
        """One ``hibench describe`` call, parsed; ``None`` when it fails. A refused
        ``--track`` (exit 2) marks this hibench as having no tracks."""
        r = _run_text(argv + (["--track", track] if track else []), CHECK_TIMEOUT)
        try:
            got = (parse_describe(json.loads(r.stdout), suite)
                   if r is not None and r.returncode == 0 else None)
        except ValueError:
            got = None
        if track and got is None and r is not None and r.returncode == 2:
            self._has_tracks[hibench] = False
        return got

    def _read(self, hibench: str, suite: str, variant: Optional[str],
              entry: Optional[Dict[str, Any]], option: Optional[str] = None) -> Dict[str, Any]:
        static = STATIC[suite]
        opt = static["variants"]
        if self._describe_ok(hibench):
            argv = [hibench, "describe", suite, "--json"]
            if option is None:
                d0 = self._cache.get((suite, None))
                var = (d0[1].get("variants") if d0 else None) or opt
                option = var["option"] if var else None
            if variant and option:
                argv += ["-o", f"{option}={variant}"]
            # The agent options (AGENT_OPTIONS) when describe with them reports their mode.
            agent_opts = AGENT_OPTIONS.get(suite) or {}
            extra = [a for k, (v, _) in agent_opts.items() for a in ("-o", f"{k}={v}")]
            # The agent track's budgets when hibench has tracks; a hibench without them
            # refuses --track (argparse), and is asked again without it.
            got = None
            for track in ([AGENT_TRACK] if self._has_tracks.get(hibench) is not False else []) + [None]:
                got = self._describe(argv + extra, suite, track, hibench) if extra else None
                if got is not None:
                    modes = set(got["robot"].get("action_modes") or ())
                    if all(m in modes for _, m in agent_opts.values()):
                        got["agent_options"] = {k: v for k, (v, _) in agent_opts.items()}
                    else:
                        got = None   # a hibench without the options: described as before
                if got is None:
                    got = self._describe(argv, suite, track, hibench)
                if got is not None:
                    break
            if got is not None:
                got.setdefault("agent_options", {})
                got["title"] = static["title"]
                return got
        # TEMPORARY fallback (no describe): the static table, hibench tasks and the setup check.
        argv = [hibench, "tasks", suite]
        if variant and opt:
            argv += ["-o", f"{opt['option']}={variant}"]
        r = _run_text(argv, CHECK_TIMEOUT)
        tasks = parse_tasks(r.stdout) if r is not None and r.returncode == 0 else []
        if entry is None:
            ready, why = False, f"hibench has no suite {suite}"
        elif not entry["checked"]:
            ready, why = False, ("hibench has no setup check for this suite, so hiUI cannot tell "
                                 "which environment runs it")
        elif not entry["python"]:
            ready, why = False, entry["why"]
        else:
            ready = entry["ready"] is True
            why = "" if ready else "; ".join(entry.get("missing") or []) or \
                f"hibench setup {suite} --check says it is not ready"
        robot = dict(static["robot"])
        if variant and variant in (static.get("variant_modes") or {}):
            robot["action_modes"] = list(static["variant_modes"][variant])
        var = None
        if opt:
            var = {**opt, "values": list(opt["values"]),
                   "current": variant if variant in opt["values"] else opt["default"]}
        return {"title": static["title"], "robot": robot,
                "simulator": static["simulator"], "tasks": tasks, "ready": ready, "why": why,
                "env": None, "python": None, "one_episode": None, "variants": var,
                "track": "standard", "step_factor": 1, "source": "static",
                "problem": "" if tasks else f"hibench tasks {suite} gave no tasks"}

    def _variant_modes(self, hibench: str, suite: str, var: Dict[str, Any],
                       base: Dict[str, Any], entry: Optional[Dict[str, Any]]
                       ) -> Dict[str, List[str]]:
        """Each variant's robot action modes: from the static table without describe, from
        describe's ``variants.robots`` when it has them, else one ``describe -o <option>=<v>``
        per other variant (in parallel, cached as suites; a hibench before 4d5f428)."""
        if base["source"] == "static":
            return dict(STATIC[suite].get("variant_modes") or {})
        if base.get("variant_modes"):
            return dict(base["variant_modes"])
        out = {var["current"]: base["robot"].get("action_modes") or []}
        others = [v for v in var["values"] if v != var["current"]]
        with ThreadPoolExecutor(max_workers=max(len(others), 1)) as pool:
            got = dict(zip(others, pool.map(
                lambda v: self._read(hibench, suite, v, entry, option=var["option"]), others)))
        now = time.monotonic()
        for v, d in got.items():
            d["suite"], d["panel_note"] = suite, panel_note(d["robot"].get("action_modes") or [])
            d["trial_pick"] = bool(d["one_episode"]) and any("{trial}" in a
                                                             for a in d["one_episode"])
            with self._lock:
                self._cache[(suite, v)] = (now, d)
            out[v] = d["robot"].get("action_modes") or []
        return out

    def suite(self, suite: str, variant: Optional[str] = None,
              refresh: bool = False) -> Dict[str, Any]:
        """One suite: ``title``, ``robot``, ``simulator``, ``tasks``, ``ready``, ``why``,
        ``variants``, ``trial_pick`` (any trial can be started) and ``source``."""
        hibench = self._hibench()
        key = (suite, variant or None)
        with self._lock:
            hit = self._cache.get(key)
            if hit and not refresh and time.monotonic() - hit[0] < TTL:
                return hit[1]
        # hibench describe says itself whether the suite is ready and which python runs it.
        # Only a hibench without describe needs the setup check of every suite (about 40 s
        # for 23 suites), so the launcher's suite list is read only then.
        entry = None
        if not self._describe_ok(hibench):
            info = self.launcher.suites(refresh=refresh)
            entry = next((s for s in info["suites"] if s["name"] == suite), None)
        out = self._read(hibench, suite, variant or None, entry)
        out["suite"] = suite
        out["panel_note"] = panel_note(out["robot"].get("action_modes") or [])
        var = out.get("variants")
        if var and not var["changes_tasks"] and not variant:
            # Same tasks, another robot per variant: what the agent panel can do with each,
            # and the variant to start with (the default, unless the panel cannot drive it).
            modes = self._variant_modes(hibench, suite, var, out, entry)
            var["info"] = {v: {"action_modes": m, "panel_note": panel_note(m)}
                           for v, m in modes.items()}
            var["pick"] = next((v for v in [var["default"], *var["values"]]
                                if v in var["info"] and not var["info"][v]["panel_note"]),
                               var["default"])
        elif var:
            var["pick"] = var["default"]
        out["trial_pick"] = bool(out["one_episode"]) and any(
            "{trial}" in a for a in out["one_episode"])
        if not agent_policy():
            out["ready"], out["why"] = False, f"the hiui_agent policy is missing ({POLICY_FILE})"
        with self._lock:
            self._cache[key] = (time.monotonic(), out)
        return out

    def cards(self, refresh: bool = False) -> Dict[str, Any]:
        """``available``, ``why`` and one card per suite in :data:`SUITES` (no task list)."""
        try:
            self._hibench()
        except LaunchError as e:
            return {"available": False, "why": str(e), "suites": []}
        # The suites in parallel: each is one or more hibench processes (1-6 s each).
        with ThreadPoolExecutor(max_workers=len(SUITES)) as pool:
            got = list(pool.map(lambda s: self.suite(s, refresh=refresh), SUITES))
        out = [{k: v for k, v in d.items() if k not in ("tasks", "python", "one_episode")}
               | {"n_tasks": len(d["tasks"])} for d in got]
        return {"available": True, "why": "", "suites": out}

    def start(self, req: Dict[str, Any], by: Optional[str] = None) -> Dict[str, Any]:
        """Start one episode: ``suite``, ``task``, ``trial`` (default 0), ``variant``."""
        suite = canonical(req.get("suite"))
        if suite is None:
            raise LaunchError(400, "bench_no_suite", "not a suite of the benchmark section",
                              suite=str(req.get("suite"))[:64])
        variant = req.get("variant") or None
        if variant is not None and (not isinstance(variant, str) or not VALUE_RE.match(variant)):
            raise LaunchError(400, "bench_bad_field", "variant: a name", field="variant")
        d = self.suite(suite)
        if variant is not None:
            var = d.get("variants")
            if not var or variant not in var["values"]:
                raise LaunchError(400, "bench_bad_field", f"{suite} has no variant {variant!r}",
                                  field="variant")
            d = self.suite(suite, variant)
        if not d["ready"]:
            raise LaunchError(409, "bench_not_ready", f"{suite} is not ready: {d['why']}",
                              suite=suite, why=d["why"])
        task, trial = req.get("task"), req.get("trial", 0)
        if _int(task) is None or task not in {t["id"] for t in d["tasks"]}:
            raise LaunchError(400, "bench_bad_field", f"{suite} has no task {task!r}", field="task")
        tk = next(t for t in d["tasks"] if t["id"] == task)
        if tk.get("assets") is False:
            raise LaunchError(409, "bench_task_assets",
                              f"{suite} task {task}: its assets are not on this machine",
                              suite=suite, task=task)
        n = tk["trials"]
        if _int(trial) is None or (n is not None and trial >= n):
            raise LaunchError(400, "bench_bad_field", "trial: 0 .. the task's trials - 1",
                              field="trial")
        args = episode_args(d["one_episode"], task, trial)
        if args is None:
            raise LaunchError(400, "bench_bad_field", "this hibench runs trial 0 only",
                              field="trial")
        if d.get("track") == AGENT_TRACK and "--track" not in args:
            args += ["--track", AGENT_TRACK]   # describe's one_episode has it; once only
        options = dict(d.get("agent_options") or {})
        if variant and d["variants"]:
            options[d["variants"]["option"]] = variant
        return self.launcher.start({"suite": suite, "policy": agent_policy(), "options": options,
                                    "policy_options": policy_options()},
                                   by=by, extra=args, python=d["python"],
                                   track=d.get("track") or "standard")


class StartEpisode(BaseModel):
    """``POST /api/bench/catalog/start``."""
    suite: str
    task: int
    trial: int = 0
    variant: Optional[str] = None


def register(app: Any, launcher: Optional[Launcher], accounts: bool) -> None:
    """``GET /api/bench/catalog``, ``GET /api/bench/catalog/{suite}`` and
    ``POST /api/bench/catalog/start``."""
    cat = Catalog(launcher) if launcher is not None else None

    def get() -> Catalog:
        if cat is None:
            raise HTTPException(404, "this server does not start hiBench runs")
        return cat

    def refuse(e: LaunchError) -> JSONResponse:
        return JSONResponse({"detail": str(e), "code": e.code, "args": e.params},
                            status_code=e.status)

    @app.get("/api/bench/catalog")
    def catalog(refresh: bool = False):
        """The benchmark section's cards, and its Featured suites in order (``featured``,
        from ``presets.yaml``)."""
        try:
            return {**get().cards(refresh=refresh), "featured": presets.bench_featured()}
        except LaunchError as e:
            return refuse(e)

    @app.get("/api/bench/catalog/{suite}")
    def catalog_suite(suite: str, variant: Optional[str] = None):
        """One suite with its tasks (of ``variant``, else the default one)."""
        c = get()
        s = canonical(suite)
        if s is None or not NAME_RE.match(s):
            raise HTTPException(404, f"no such suite {suite!r}")
        if variant is not None and not VALUE_RE.match(variant):
            raise HTTPException(400, "variant: a name")
        try:
            d = c.suite(s)
            var = d.get("variants")
            if variant and variant != (var or {}).get("default"):
                if not var or variant not in var["values"]:
                    raise HTTPException(400, f"{s} has no variant {variant!r}")
                d = c.suite(s, variant)
        except LaunchError as e:
            return refuse(e)
        return {k: v for k, v in d.items() if k != "python"}

    @app.post("/api/bench/catalog/start")
    def catalog_start(req: StartEpisode, request: Request):
        c = get()
        denied = request_denied(request, accounts)
        if denied is not None:
            return denied
        user = getattr(request.state, "user", None)
        try:
            return c.start(req.model_dump(), by=(user or {}).get("name"))
        except LaunchError as e:
            return refuse(e)
