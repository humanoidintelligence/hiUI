"""Start one ``hibench run`` from the Bench page, watch its output, stop it.

hiBench lives in each suite's own environment, so hiUI never imports it: it runs the
``hibench`` command. The command found first (``$HIUI_HIBENCH``, else ``hibench`` on ``PATH``)
answers ``hibench setup --all --check --json --no-smoke`` (only checks, installs nothing): each
suite with a manifest is a ``targets[]`` entry with its environment prefix (``path``) and
``python`` (``null`` until the environment is built).
A run of such a suite is ``<python> -m hibench.cli run ...``; a suite ``hibench list`` names
without a manifest (``reach``, ``simple``) runs with the found ``hibench`` itself, and the page
marks it "environment not checked".

What a person submits is arbitrary code (a policy path is a Python file that gets imported), so
every field is checked, the process is started from an argument list (no shell), and only an
admin or a logged-in user may start one (``hiui.server``). One run at a time.

Every run gets the environment variables the ``hiui_agent`` policy
(``examples/benchmark/hibench_policy.py``) needs for agent mode on its episodes:
``HIUI_BENCH_TOKEN`` (a fresh MCP bearer token, never in argv, the page or the results) and
``HIUI_BENCH_LINK`` (a fresh 0700 directory, removed when the run ends); see hiui.agent.bench.

Stopping sends SIGINT to the run's process group (hiBench closes the evaluator and the episode
log), then SIGTERM after ``HIUI_BENCH_STOP_S`` seconds (default 10), then SIGKILL after as long
again.
"""

from __future__ import annotations

import collections
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

#: Seconds between SIGINT and SIGTERM when a run is stopped (``$HIUI_BENCH_STOP_S``).
STOP_S = 10.0
#: How long the setup report and the suite list are reused before they are asked again.
SUITES_TTL = 60.0
#: Seconds the setup check and ``hibench list`` may take.
CHECK_TIMEOUT = 120.0
#: Lines of the run's output kept for the page.
LOG_LINES = 400
#: A socket path longer than this does not fit ``sockaddr_un`` on every system (macOS: 104).
SOCK_MAX = 100


def _mkdir_0700(path: Path) -> bool:
    """Make ``path`` (mode 0700) if needed; whether that worked."""
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        return False
    return True


def _private_dir(path: Path) -> bool:
    """Make ``path`` (mode 0700) if needed; whether it is a folder only this user can use.

    A folder under /tmp could have been made by someone else first: it must be ours, not a
    symlink, and closed to group and others.
    """
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        st = os.lstat(path)
    except OSError:
        return False
    return (stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()
            and not st.st_mode & 0o077)


def socket_dir(live_dir: Path, name_len: int) -> Optional[Path]:
    """A folder for a monitor socket whose name (with its ``/``) is ``name_len`` bytes long.

    ``live_dir`` when the socket path fits ``SOCK_MAX``; else a short per-user folder:
    ``$XDG_RUNTIME_DIR/hiui-bench``, then ``/tmp/hiui-<uid>``. None when none fits.
    """
    tries = [Path(live_dir)]
    if os.environ.get("XDG_RUNTIME_DIR"):
        tries.append(Path(os.environ["XDG_RUNTIME_DIR"]) / "hiui-bench")
    tries.append(Path(tempfile.gettempdir()) / f"hiui-{os.getuid()}")
    for d in tries:
        if len(os.fsencode(str(d))) + name_len > SOCK_MAX:
            continue
        if _mkdir_0700(d) if d == Path(live_dir) else _private_dir(d):
            return d
    return None


NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")
#: A registered policy name, ``pkg.module:Class`` or ``/abs/file.py:Class``.
POLICY_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
MODULE_RE = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_][\w.]*$")
OPTION_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,63}$")
TASKS_RE = re.compile(r"^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$")
MAX_OPTIONS = 32
MAX_VALUE = 1000


class LaunchError(Exception):
    """A request the launcher refuses: ``status`` is the HTTP status, ``code`` a key the page
    translates, ``params`` the values its message is filled with."""

    def __init__(self, status: int, code: str, message: str, **params: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.params = params


def stop_seconds() -> float:
    """``$HIUI_BENCH_STOP_S`` when it is a number >= 0, else :data:`STOP_S`."""
    try:
        v = float(os.environ.get("HIUI_BENCH_STOP_S", ""))
    except ValueError:
        return STOP_S
    return v if v >= 0 else STOP_S


def find_hibench() -> Optional[str]:
    """``$HIUI_HIBENCH`` (a path or a command name), else ``hibench`` on ``PATH``."""
    name = os.environ.get("HIUI_HIBENCH") or "hibench"
    path = shutil.which(os.path.expanduser(name))
    return os.path.abspath(path) if path else None


def _option_args(flag: str, options: Any, what: str) -> List[str]:
    """``{"k": v}`` -> ``[flag, "k=v", ...]``; non-strings are passed as JSON (hiBench reads
    each value with ``json.loads`` and keeps the text when that fails)."""
    if options is None:
        return []
    if not isinstance(options, dict):
        raise LaunchError(400, "bench_bad_field", f"{what} must be an object", field=what)
    if len(options) > MAX_OPTIONS:
        raise LaunchError(400, "bench_bad_field", f"{what}: at most {MAX_OPTIONS} entries",
                          field=what)
    out: List[str] = []
    for k, v in options.items():
        if not isinstance(k, str) or not OPTION_KEY_RE.match(k):
            raise LaunchError(400, "bench_bad_field", f"{what}: bad key {k!r}", field=what)
        if isinstance(v, str):
            text = v
        elif v is None or isinstance(v, (bool, int, float)):
            text = json.dumps(v)
        else:
            raise LaunchError(400, "bench_bad_field", f"{what}: {k} must be a string, number "
                              "or boolean", field=what)
        if len(text) > MAX_VALUE or any(c in text for c in "\0\n\r"):
            raise LaunchError(400, "bench_bad_field", f"{what}: bad value for {k}", field=what)
        out += [flag, f"{k}={text}"]
    return out


def check_policy(policy: Any) -> str:
    """The policy as ``hibench run --policy`` takes it, or :class:`LaunchError`.

    A registered name, ``pkg.module:Class``, or ``<absolute path>.py:Class`` naming a file
    that exists. A relative path is refused: hiUI's working directory is not the person's.
    """
    if not isinstance(policy, str) or not policy or len(policy) > 1024 or "\0" in policy:
        raise LaunchError(400, "bench_bad_field", "policy is required", field="policy")
    if POLICY_NAME_RE.match(policy) or MODULE_RE.match(policy):
        return policy
    path, sep, cls = policy.rpartition(":")
    if sep and path.endswith(".py") and re.match(r"^[A-Za-z_][\w.]*$", cls):
        p = Path(path).expanduser()
        if not p.is_absolute():
            raise LaunchError(400, "bench_policy_path", "a policy file must be an absolute path",
                              path=path)
        if not p.is_file():
            raise LaunchError(400, "bench_policy_missing", f"no such policy file: {p}",
                              path=str(p))
        return f"{p}:{cls}"
    raise LaunchError(400, "bench_bad_field", "policy must be a registered name, "
                      "module:Class or /path/file.py:Class", field="policy")


def _conda_env_vars(prefix: Optional[str]) -> Dict[str, str]:
    """Variables ``conda env config vars set`` stored for the environment at ``prefix``.

    Activating the environment sets them; hiUI runs its python without activating it, so it
    reads them from ``<prefix>/conda-meta/state`` (hiBench's setup puts ``MUJOCO_GL`` and
    suite paths there).
    """
    if not prefix:
        return {}
    try:
        data = json.loads((Path(prefix) / "conda-meta" / "state").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    env = data.get("env_vars") if isinstance(data, dict) else None
    if not isinstance(env, dict):
        return {}
    return {str(k): str(v) for k, v in env.items() if isinstance(k, str)}


def _run_text(argv: List[str], timeout: float) -> Optional[subprocess.CompletedProcess]:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None


def read_suites(hibench: str) -> Dict[str, Any]:
    """The suites ``hibench`` can run and with which python.

    Each item: ``name``, ``checked`` (it has a setup manifest), ``ready`` (its check passed),
    ``python`` (what to run it with, ``None`` when its environment is not built), ``prefix``
    and ``why`` (why it cannot run, ``""`` when it can).
    """
    suites: Dict[str, Dict[str, Any]] = {}
    report = _run_text([hibench, "setup", "--all", "--check", "--json", "--no-smoke"],
                       CHECK_TIMEOUT)
    problem = ""
    data: Any = None
    if report is not None:
        try:
            data = json.loads(report.stdout)
        except ValueError:
            problem = "hibench setup --check --json gave no report"
    else:
        problem = "hibench setup --check --json did not finish"
    for t in (data or {}).get("targets") or [] if isinstance(data, dict) else []:
        if not isinstance(t, dict) or not isinstance(t.get("target"), str):
            continue
        # hiBench's report: ``path`` is the environment prefix (always given), ``python`` its
        # interpreter or null when the environment is not built. Older reports have no
        # ``python``; then ``<path>/bin/python`` is used if it exists.
        prefix = t.get("path")
        prefix = prefix if isinstance(prefix, str) and prefix else None
        python = t.get("python") if isinstance(t.get("python"), str) else None
        if python is None and prefix:
            python = str(Path(prefix) / "bin" / "python")
        if python is not None and not os.path.isfile(python):
            python = None
        why = "" if python else "its environment is not built (hibench install " + \
            t["target"] + ")"
        # What a person still has to do: the required items that did not pass.
        missing = [f"{i.get('name')}: {i.get('reason')}" for i in t.get("items") or []
                   if isinstance(i, dict) and i.get("required") and i.get("status") != "ok"]
        suites[t["target"]] = {"name": t["target"], "checked": True,
                               "ready": t.get("ready") is True, "prefix": prefix,
                               "python": python, "why": why, "missing": missing}
    listed = _run_text([hibench, "list"], CHECK_TIMEOUT)
    if listed is not None and listed.returncode == 0:
        for line in listed.stdout.splitlines():
            name = line.strip()
            if NAME_RE.match(name) and name not in suites:
                # No manifest: runs in the environment of the hibench that was found.
                suites[name] = {"name": name, "checked": False, "ready": None, "prefix": None,
                                "python": None, "why": "", "missing": []}
    elif not suites:
        problem = problem or "hibench list failed"
    return {"suites": [suites[k] for k in sorted(suites)], "problem": problem}


class Launcher:
    """At most one ``hibench run`` started from the page, its output and how it ended.

    ``results`` is the Bench page's results directory (each run writes
    ``<results>/ui/<id>.json`` and its episode log there, so the run list shows it);
    ``live_dir`` is where a run's monitor socket goes when hiBench takes ``--monitor``.
    """

    def __init__(self, results: Path, live_dir: Optional[Path] = None,
                 find: Callable[[], Optional[str]] = find_hibench) -> None:
        self.results = Path(results).expanduser()
        self.live_dir = Path(live_dir).expanduser() if live_dir else None
        self._find = find
        self._lock = threading.Lock()
        self._suites: Optional[Dict[str, Any]] = None
        self._suites_at = 0.0
        self._monitor_ok: Dict[str, bool] = {}
        self._proc: Optional[subprocess.Popen] = None
        self._log: collections.deque = collections.deque(maxlen=LOG_LINES)
        self._run: Optional[Dict[str, Any]] = None
        #: The run's agent link (``run``, ``link``, ``token``): never in :meth:`status`.
        self._agent: Optional[Dict[str, Any]] = None
        #: Called with no arguments after a run starts (hiUI's live view connects then).
        self.on_start: Optional[Callable[[], Any]] = None

    # ------------------------------------------------------------- what can run

    def hibench(self) -> Optional[str]:
        """The hibench command this launcher runs, ``None`` when it is not installed."""
        return self._find()

    def suites(self, refresh: bool = False) -> Dict[str, Any]:
        """``available``, ``hibench`` (its path), ``why`` (when not available) and ``suites``."""
        hibench = self._find()
        if hibench is None:
            return {"available": False, "hibench": None, "suites": [], "problem": "",
                    "why": "hibench is not installed: put it on PATH or set HIUI_HIBENCH"}
        with self._lock:
            fresh = (self._suites is not None and self._suites.get("hibench") == hibench
                     and time.monotonic() - self._suites_at < SUITES_TTL)
            if fresh and not refresh:
                return self._suites
        out = {"available": True, "hibench": hibench, "why": "", **read_suites(hibench)}
        with self._lock:
            self._suites, self._suites_at = out, time.monotonic()
        return out

    def _monitor_supported(self, argv0: List[str]) -> bool:
        """Whether this hibench's ``run`` takes ``--monitor`` (asked once per command)."""
        key = " ".join(argv0)
        if key not in self._monitor_ok:
            r = _run_text([*argv0, "run", "--help"], 60.0)
            self._monitor_ok[key] = r is not None and "--monitor" in (r.stdout or "")
        return self._monitor_ok[key]

    # ------------------------------------------------------------- start / stop

    def _argv(self, req: Dict[str, Any], python: Optional[str] = None) -> Dict[str, Any]:
        """Check a start request; the suite entry, the command and the run's tail arguments.
        ``python``: the interpreter hibench describe says runs the suite (then the setup
        check's environment is not needed)."""
        if not isinstance(req, dict):
            raise LaunchError(400, "bench_bad_field", "the request must be an object",
                              field="request")
        suite = req.get("suite")
        if not isinstance(suite, str) or not NAME_RE.match(suite):
            raise LaunchError(400, "bench_bad_field", "suite is required", field="suite")
        if python:
            # hibench describe named the suite's python: the setup check of every suite
            # (about 40 s) adds nothing to it.
            hibench = self._find()
            if hibench is None:
                raise LaunchError(409, "bench_unavailable",
                                  "hibench is not installed: put it on PATH or set HIUI_HIBENCH")
            info = {"hibench": hibench, "suites": [
                {"name": suite, "checked": True, "ready": True, "python": python,
                 "prefix": str(Path(python).parent.parent), "why": "", "missing": []}]}
        else:
            info = self.suites()
            if not info["available"]:
                raise LaunchError(409, "bench_unavailable", info["why"])
        entry = next((s for s in info["suites"] if s["name"] == suite), None)
        if entry is None:
            raise LaunchError(400, "bench_no_suite", f"hibench has no suite {suite!r}",
                              suite=suite)
        if entry["checked"] and not entry["python"] and not python:
            raise LaunchError(409, "bench_env_missing", f"{suite}: {entry['why']}", suite=suite)
        policy = check_policy(req.get("policy"))
        tail = ["--policy", policy]
        tasks = req.get("tasks") or ""
        if not isinstance(tasks, str) or (tasks and not TASKS_RE.match(tasks)) or len(tasks) > 200:
            raise LaunchError(400, "bench_bad_field", "tasks: ids such as 0-9 or 0,2,4",
                              field="tasks")
        if tasks:
            tail += ["--tasks", tasks]
        for key, flag, hi in (("trials", "--trials", 10000), ("max_steps", "--max-steps", 10**7)):
            v = req.get(key)
            if v in (None, ""):
                continue
            if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= hi:
                raise LaunchError(400, "bench_bad_field", f"{key}: a whole number 1..{hi}",
                                  field=key)
            tail += [flag, str(v)]
        tail += _option_args("--option", req.get("options"), "options")
        tail += _option_args("--policy-option", req.get("policy_options"), "policy_options")
        if req.get("continue_on_error") is True:
            tail.append("--continue-on-error")
        argv0 = ([entry["python"], "-m", "hibench.cli"] if entry["checked"]
                 else [info["hibench"]])
        return {"entry": entry, "argv0": argv0, "tail": tail, "policy": policy}

    def start(self, req: Dict[str, Any], by: Optional[str] = None,
              extra: Optional[List[str]] = None, python: Optional[str] = None,
              track: str = "standard") -> Dict[str, Any]:
        """Start ``hibench run`` for ``req`` (suite, policy, tasks, trials, max_steps, options,
        policy_options, continue_on_error). 409 while one runs.

        For :mod:`hiui.bench.catalog` only: ``extra`` are more ``run`` arguments it built itself
        (one episode), ``python`` the interpreter hibench said runs the suite, ``track`` the
        hibench track ``extra`` asks for (shown by the agent panel with the step budget).
        """
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                raise LaunchError(409, "bench_busy", "a run started here is still going")
        plan = self._argv(req, python)
        entry, argv0 = plan["entry"], plan["argv0"]
        prefix = entry["prefix"]
        if python:
            argv0 = [python, "-m", "hibench.cli"]
            prefix = str(Path(python).parent.parent)   # <prefix>/bin/python
        plan["tail"] += list(extra or [])
        stamp = time.strftime("%Y%m%d-%H%M%S")
        run_id = f"{stamp}-{entry['name']}-{secrets.token_hex(2)}"
        out_dir = self.results / "ui"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{run_id}.json"
        argv = [*argv0, "run", entry["name"], *plan["tail"], "--out", str(out)]
        monitor, no_monitor = None, ""
        if self.live_dir is not None and self._monitor_supported(argv0):
            name = f"{secrets.token_hex(4)}.sock"
            where = socket_dir(self.live_dir, len(name) + 1)
            if where is None:
                no_monitor = (f"no live view: no folder for the monitor socket is short enough "
                              f"({self.live_dir} is too long and /tmp is not usable)")
            else:
                monitor = where / name
                argv += ["--monitor", str(monitor)]
        env = dict(os.environ)
        env.update(_conda_env_vars(prefix))
        env["PYTHONUNBUFFERED"] = "1"
        link = tempfile.mkdtemp(prefix="hiui-bench-")   # 0700
        token = secrets.token_urlsafe(32)
        env["HIUI_BENCH_LINK"], env["HIUI_BENCH_TOKEN"] = link, token
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, cwd=str(out_dir), env=env,
                                    start_new_session=True, text=True, errors="replace",
                                    bufsize=1)
        except OSError as e:
            shutil.rmtree(link, ignore_errors=True)
            raise LaunchError(500, "bench_start_failed", f"could not start hibench: {e}",
                              why=str(e))
        with self._lock:
            self._proc = proc
            self._log.clear()
            if no_monitor:
                self._log.append(f"hiui: {no_monitor}")
            self._run = {"id": f"ui/{run_id}", "suite": entry["name"], "policy": plan["policy"],
                         "argv": argv, "pid": proc.pid, "by": by, "started": time.time(),
                         "ended": None, "returncode": None, "stopping": False,
                         "stopped": False, "checked": entry["checked"],
                         "monitor": str(monitor) if monitor else None,
                         "no_monitor": no_monitor}
            self._agent = {"run": f"ui/{run_id}", "link": link, "token": token,
                           "pid": proc.pid, "track": track}
        threading.Thread(target=self._read, args=(proc, link), daemon=True,
                         name="hibench-run-output").start()
        if self.on_start is not None:
            self.on_start()
        return self.status()

    def _read(self, proc: subprocess.Popen, link: Optional[str] = None) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            with self._lock:
                self._log.append(line.rstrip("\n")[:2000])
        code = proc.wait()
        with self._lock:
            if self._run is not None and self._run["pid"] == proc.pid:
                self._run["ended"] = time.time()
                self._run["returncode"] = code
        if link:
            shutil.rmtree(link, ignore_errors=True)

    def _signal(self, proc: subprocess.Popen, sig: int) -> None:
        try:
            os.killpg(proc.pid, sig)   # the run and whatever it started (a policy server)
        except (ProcessLookupError, PermissionError):
            pass

    def stop(self, wait_s: Optional[float] = None) -> Dict[str, Any]:
        """SIGINT now; SIGTERM after ``wait_s`` (default :func:`stop_seconds`), SIGKILL after as
        long again. Returns at once; 409 when nothing runs."""
        wait_s = stop_seconds() if wait_s is None else wait_s
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                raise LaunchError(409, "bench_not_running", "no run started here is going")
            assert self._run is not None
            if self._run["stopping"]:
                return self._status_locked()
            self._run["stopping"] = self._run["stopped"] = True
        self._signal(proc, signal.SIGINT)

        def escalate() -> None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    proc.wait(timeout=wait_s)
                    return
                except subprocess.TimeoutExpired:
                    self._signal(proc, sig)

        threading.Thread(target=escalate, daemon=True, name="hibench-run-stop").start()
        return self.status()

    def close(self, wait_s: float = 3.0) -> None:
        """Stop a run still going when hiUI exits (it runs in its own process group)."""
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            self.stop(wait_s)
        except LaunchError:
            return
        try:
            proc.wait(timeout=2 * wait_s + 1)
        except subprocess.TimeoutExpired:
            pass

    def agent_link(self) -> Optional[Dict[str, Any]]:
        """The current run's agent link: ``run`` (its id), ``link`` (directory), ``token``,
        ``going``. ``None`` before the first run. For hiui.server only: it holds the token."""
        with self._lock:
            if self._agent is None or self._run is None:
                return None
            return {**self._agent, "going": self._run["ended"] is None}

    def _status_locked(self) -> Dict[str, Any]:
        run = dict(self._run) if self._run else None
        if run is not None:
            run["state"] = ("running" if run["ended"] is None and not run["stopping"]
                            else "stopping" if run["ended"] is None else "ended")
        return {"run": run, "log": list(self._log)}

    def status(self) -> Dict[str, Any]:
        """The run started here (``None`` before the first) and its last output lines."""
        with self._lock:
            return self._status_locked()


class StartRequest(BaseModel):
    """``POST /api/bench/launch``: what ``hibench run`` gets (checked by :meth:`Launcher.start`)."""
    suite: str
    policy: str
    tasks: str = ""
    trials: Optional[int] = None
    max_steps: Optional[int] = None
    options: Dict[str, Any] = Field(default_factory=dict)
    policy_options: Dict[str, Any] = Field(default_factory=dict)
    continue_on_error: bool = False


def may_start(user: Optional[dict], accounts: bool) -> Optional[str]:
    """Why ``user`` may not start or stop a run (``None``: may). Without accounts (this machine
    only) anyone who opens the page may; with them, an approved account that is not an
    ``agent``."""
    if not accounts:
        return None
    if user is None:
        return "Please log in first"
    if user.get("role") == "agent" and not user.get("admin"):
        return "An agent account may not start or stop evaluations"
    return None


def request_denied(request: Request, accounts: bool) -> Optional[JSONResponse]:
    """The 403 for a request that may not start or stop a run, else ``None``."""
    why = may_start(getattr(request.state, "user", None), accounts)
    if why:
        return JSONResponse({"detail": why, "code": "bench_not_allowed", "args": {}},
                            status_code=403)
    # A page on another site may post to this one; only this page may start code.
    origin = request.headers.get("origin")
    if origin and origin.split("://", 1)[-1] != request.headers.get("host"):
        return JSONResponse({"detail": "cross-site request refused",
                             "code": "bench_not_allowed", "args": {}}, status_code=403)
    return None


def register(app: Any, launcher: Optional[Launcher], accounts: bool) -> None:
    """``GET /api/bench/launch``, ``POST /api/bench/launch/suites``,
    ``POST /api/bench/launch`` (start) and ``POST /api/bench/launch/stop``."""
    def refuse(e: LaunchError) -> JSONResponse:
        return JSONResponse({"detail": str(e), "code": e.code, "args": e.params},
                            status_code=e.status)

    def guard(request: Request) -> Optional[JSONResponse]:
        return request_denied(request, accounts)

    def get() -> Launcher:
        if launcher is None:
            raise HTTPException(404, "this server does not start hiBench runs")
        return launcher

    @app.get("/api/bench/launch")
    def launch_state(request: Request):
        """Whether hibench is there, its suites, the run started here and its output."""
        lc = get()
        user = getattr(request.state, "user", None)
        return {**lc.suites(), **lc.status(), "may_start": may_start(user, accounts) is None}

    @app.post("/api/bench/launch/suites")
    def launch_refresh(request: Request):
        """Ask hibench for its suites again (the setup check, a few seconds)."""
        lc = get()
        return lc.suites(refresh=True)

    @app.post("/api/bench/launch")
    def launch_start(req: StartRequest, request: Request):
        lc = get()
        denied = guard(request)
        if denied is not None:
            return denied
        user = getattr(request.state, "user", None)
        try:
            return lc.start(req.model_dump(), by=(user or {}).get("name"))
        except LaunchError as e:
            return refuse(e)

    @app.post("/api/bench/launch/stop")
    def launch_stop(request: Request):
        lc = get()
        denied = guard(request)
        if denied is not None:
            return denied
        try:
            return lc.stop()
        except LaunchError as e:
            return refuse(e)
