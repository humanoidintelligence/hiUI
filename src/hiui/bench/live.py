"""Watch the ``hibench run`` started from the Bench page live, through its monitor socket.

hiBench's ``run --monitor PATH`` serves hiRobot's live monitor (``hirobot.record.live``) at
``PATH``: an AF_UNIX stream socket that writes UTF-8 JSON, one object per line, and reads
nothing. Every message has ``type`` and ``t``; ``hello`` comes first, then the last
``run_start`` / ``episode_start`` (and ``episode_end`` / ``run_end`` when one came after them)
again, then ``state``, ``frame``, ``command``, ``heartbeat`` and ``event``. Unknown types and
fields are ignored. The format is hiRobot's ``docs/live.md``; hiUI reads it itself and never
imports hiRobot's live module. Force and tactile fields are checked by :mod:`hiui.robot.force`.

A :class:`Client` reads one socket on a thread and keeps only the newest of everything: the
state, each camera's last JPEG (passed to the browser as it came, not re-encoded), the last
command, the current run and episode, and the last few ``episode_end`` records. What comes
from the socket is not trusted: numbers are checked, strings cut short, a frame must look like
a JPEG, and a line longer than :data:`MAX_LINE` drops the connection.

Connection states (``status`` in :meth:`Client.snapshot`):

- ``waiting``: the socket is not there yet (hibench is still starting);
- ``connecting``: connected, no ``hello`` yet;
- ``live``: state, frames or commands arrived in the last :data:`IDLE_S` seconds;
- ``idle``: only heartbeats (the robot is not being read: a paused policy, or hiBench's
  ``idle`` policy, which reads no observations);
- ``down``: the connection was lost (nothing for :data:`SILENCE_S` seconds, an error, a line too
  long); it is tried again with a growing delay;
- ``full``: the monitor closed the connection before ``hello`` (more than ``max_clients``);
- ``ended``: the run is over and the socket is gone;
- ``unavailable``: the run ended without the socket ever answering (hibench could not open the
  monitor, e.g. ``hirobot[live]`` is not installed).
"""

from __future__ import annotations

import base64
import binascii
import collections
import json
import math
import os
import socket
import threading
import time
from typing import Any, Callable, Dict, Optional

from hiui.robot import force

#: A line longer than this (bytes, without its newline) drops the connection. A frame line is
#: about 5-80 KB with the monitor's defaults and about 1.6 MB at max_side=1024, quality=95.
MAX_LINE = 8 * 1024 * 1024
#: Nothing at all (not even a heartbeat) for this long: the connection is lost.
SILENCE_S = 3.0
#: No state, frame or command for this long while connected: only heartbeats.
IDLE_S = 3.0
#: Delay before connecting again: starts at the first, doubles up to the second.
BACKOFF = (0.2, 5.0)
#: ``episode_end`` records kept.
EPISODES = 10
#: Cameras kept (more are ignored) and the longest camera name.
MAX_CAMERAS = 8
MAX_NAME = 64
#: Most joint positions a ``scene`` may have (LIBERO task 0: 48).
MAX_SCENE_NQ = 100000
#: Longest string kept from the socket (an instruction, an error message).
MAX_TEXT = 2000
PROTOCOL = 1


def _int(v: Any, lo: int = 0, hi: int = 10**12) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def _text(v: Any, n: int = MAX_TEXT) -> Optional[str]:
    """A non-empty string cut to ``n`` characters, else ``None`` (an empty name is no name)."""
    return v[:n] if isinstance(v, str) and v else None


def _bool(v: Any) -> Optional[bool]:
    return v if isinstance(v, bool) else None


def _record(r: Any) -> Optional[Dict[str, Any]]:
    """The fields of an ``episode_end`` record the page shows."""
    if not isinstance(r, dict):
        return None
    return {"task_id": _int(r.get("task_id")), "trial": _int(r.get("trial")),
            "seed": _int(r.get("seed"), -(2**63), 2**64), "success": _bool(r.get("success")),
            "ended": _text(r.get("ended"), 64), "steps": _int(r.get("steps")),
            "wall_s": _num(r.get("wall_s")), "reward": _num(r.get("reward")),
            "error": _text(r.get("error"))}


def _rate(v: Any) -> Optional[float]:
    v = _num(v)
    return v if v is not None and 0.0 <= v <= 1.0 else None


class LineTooLong(Exception):
    """A line went past :data:`MAX_LINE` without a newline."""


class Client:
    """Reads one monitor socket on a thread until :meth:`close` or the run is over.

    ``alive()`` says whether the run is still going; once it is not and the socket does not
    answer, the client stops. ``clock`` is for tests.
    """

    def __init__(self, path: str, alive: Callable[[], bool] = lambda: True,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.path = str(path)
        self._alive = alive
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._status = "waiting"
        self._reason = ""
        self._hello: Optional[Dict[str, Any]] = None
        self._ever_hello = False
        self._connects = 0
        self._last_any = 0.0
        self._last_data = 0.0
        self._state: Optional[Dict[str, Any]] = None
        self._command: Optional[Dict[str, Any]] = None
        self._run: Optional[Dict[str, Any]] = None
        self._episode: Optional[Dict[str, Any]] = None
        self._run_end: Optional[Dict[str, Any]] = None
        self._episodes: collections.deque = collections.deque(maxlen=EPISODES)
        self._frames: Dict[str, Dict[str, Any]] = {}
        self._frame_n = 0
        # The episode's simulated world (an ``event`` of kind ``scene``: MJCF), its number
        # (one more per scene), and its newest joint positions (``scene_state``).
        self._scene: Optional[Dict[str, Any]] = None
        self._scene_n = 0
        self._scene_qpos: Optional[list] = None
        self._thread = threading.Thread(target=self._loop, daemon=True, name="bench-live")

    def start(self) -> "Client":
        self._thread.start()
        return self

    def close(self, wait_s: float = 2.0) -> None:
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(wait_s)

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    # ------------------------------------------------------------- the reading thread

    def _set(self, status: str, reason: str = "") -> None:
        with self._lock:
            self._status, self._reason = status, reason

    def _loop(self) -> None:
        delay = BACKOFF[0]
        while not self._stop.is_set():
            alive = self._alive()
            sock = None
            if os.path.exists(self.path):
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    sock.connect(self.path)
                except OSError:
                    sock.close()
                    sock = None
            if sock is None:
                with self._lock:
                    run_over = self._run_end is not None
                if run_over:   # run_end came and the monitor is gone
                    self._set("ended")
                    return
                if not alive:   # the run is over and nobody listens there
                    self._set("ended" if self._ever_hello else "unavailable",
                              "" if self._ever_hello else "no_socket")
                    return
                if self._status not in ("down", "full"):
                    self._set("waiting")
            else:
                got_hello = self._read(sock)
                if got_hello:
                    delay = BACKOFF[0]
                if self._stop.is_set():
                    return
                with self._lock:
                    run_over = self._run_end is not None and self._status == "ended"
                if run_over:
                    return
            if self._stop.wait(delay):
                return
            delay = min(delay * 2, BACKOFF[1])

    def _read(self, sock: socket.socket) -> bool:
        """Read one connection until it ends; whether it gave a ``hello``."""
        self._sock = sock
        with self._lock:
            self._connects += 1
            self._hello = None
            # A full or lost monitor keeps saying so until a hello comes (no flicker).
            if self._status not in ("full", "down"):
                self._status, self._reason = "connecting", ""
            self._last_any = self._clock()
        sock.settimeout(0.25)
        buf = bytearray()
        hello = False
        try:
            while not self._stop.is_set():
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    chunk = None
                if chunk == b"":   # EOF
                    with self._lock:
                        run_over = self._run_end is not None
                    if hello and run_over:
                        self._set("ended")
                    elif hello:
                        self._set("down", "closed")
                    else:
                        self._set("full", "")
                    return hello
                if chunk:
                    start = 0
                    while True:
                        nl = chunk.find(b"\n", start)
                        if nl < 0:
                            buf += chunk[start:]
                            break
                        buf += chunk[start:nl]
                        if len(buf) > MAX_LINE:
                            raise LineTooLong
                        hello = self._line(bytes(buf), hello)
                        buf.clear()
                        start = nl + 1
                    if len(buf) > MAX_LINE:
                        raise LineTooLong
                now = self._clock()
                with self._lock:
                    if now - self._last_any > SILENCE_S:
                        self._status, self._reason = "down", "silent"
                        return hello
                    if hello:
                        data = now - self._last_data <= IDLE_S
                        self._status = "live" if data else "idle"
        except LineTooLong:
            self._set("down", "line_too_long")
            return hello
        except OSError:
            self._set("down", "error")
            return hello
        finally:
            self._sock = None
            try:
                sock.close()
            except OSError:
                pass
        return hello

    def _line(self, raw: bytes, hello: bool) -> bool:
        """Take one message; returns whether ``hello`` has come on this connection."""
        now = self._clock()
        with self._lock:
            self._last_any = now
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return hello
        if not isinstance(msg, dict):
            return hello
        kind = msg.get("type")
        if kind == "hello":
            with self._lock:
                self._hello = {"version": _int(msg.get("version")),
                               "hirobot": _text(msg.get("hirobot"), 64),
                               "robot": _text(msg.get("robot"), MAX_NAME),
                               "force_sensors": force.clean_sensors(msg.get("force_sensors")),
                               # Whole tactile arrays come only from a monitor opened so.
                               "tactile_full": _bool((msg.get("opts") or {}).get("tactile_full")
                                                     if isinstance(msg.get("opts"), dict) else None)}
                self._ever_hello = True
                # Connected; "idle" only if no state, frame or command comes within IDLE_S.
                self._last_data = now
                self._status, self._reason = "live", ""
            return True
        if not hello:   # nothing counts before hello
            return hello
        if kind == "state":
            self._on_state(msg, now)
        elif kind == "frame":
            self._on_frame(msg, now)
        elif kind == "command":
            self._on_command(msg, now)
        elif kind == "event":
            self._on_event(msg)
        return hello   # heartbeat and unknown types: only "something came"

    def _on_state(self, msg: Dict[str, Any], now: float) -> None:
        st = {"t": _num(msg.get("t")), "step": _int(msg.get("step")),
              "refused": _int(msg.get("refused")), "robot": _text(msg.get("robot"), MAX_NAME),
              "instruction": _text(msg.get("instruction"))}
        # wrench, tactile and (monitor opened with tactile_full=True) tactile_full. A state
        # without tactile_full keeps the last whole arrays (they come at most 5 times a second).
        st.update(force.clean_state(msg))
        with self._lock:
            if "tactile_full" not in st and self._state and "tactile_full" in self._state:
                st["tactile_full"] = self._state["tactile_full"]
            self._state = st
            self._last_data = now

    def _on_frame(self, msg: Dict[str, Any], now: float) -> None:
        name = _text(msg.get("camera"), MAX_NAME)
        data = msg.get("jpeg")
        if name is None or not isinstance(data, str):
            return
        try:
            jpeg = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            return
        if not jpeg.startswith(b"\xff\xd8"):   # only a JPEG is passed on, as an image
            return
        with self._lock:
            self._last_data = now
            if name not in self._frames and len(self._frames) >= MAX_CAMERAS:
                return
            self._frame_n += 1
            self._frames[name] = {
                "jpeg": jpeg, "n": self._frame_n, "seq": _int(msg.get("seq")),
                "width": _int(msg.get("width"), 0, 100000),
                "height": _int(msg.get("height"), 0, 100000)}

    def _on_command(self, msg: Dict[str, Any], now: float) -> None:
        cmd = {"call": _text(msg.get("call"), 32), "accepted": _bool(msg.get("accepted")),
               "reason": _text(msg.get("reason"), 500), "step": _int(msg.get("step")),
               "refused": _int(msg.get("refused"))}
        with self._lock:
            self._command = cmd
            self._last_data = now
            # A command carries the newest counts; keep the state's in step with it.
            if self._state is not None:
                for k in ("step", "refused"):
                    if cmd[k] is not None:
                        self._state[k] = cmd[k]

    def _on_scene(self, msg: Dict[str, Any]) -> None:
        """``scene``: the episode's whole world as MJCF (once after each reset)."""
        xml, nq = msg.get("xml"), _int(msg.get("nq"), 0, MAX_SCENE_NQ)
        if msg.get("format") != "mjcf" or not isinstance(xml, str) or not xml or nq is None:
            return
        with self._lock:
            if self._scene is not None and self._scene["xml"] == xml:
                return   # the same world again (a replay after a reconnect, a reset)
            self._scene_n += 1
            self._scene = {"n": self._scene_n, "xml": xml, "nq": nq,
                           "task_id": _int(msg.get("task_id")), "trial": _int(msg.get("trial"))}
            self._scene_qpos = None

    def _on_scene_state(self, msg: Dict[str, Any]) -> None:
        """``scene_state``: the world's joint positions; kept only if they fit the scene."""
        q = msg.get("qpos")
        if not isinstance(q, list):
            return
        vals = [_num(v) for v in q]
        with self._lock:
            if self._scene is None or len(vals) != self._scene["nq"] or None in vals:
                return
            self._scene_qpos = vals

    def _on_event(self, msg: Dict[str, Any]) -> None:
        kind = msg.get("kind")
        if kind == "scene":
            return self._on_scene(msg)
        if kind == "scene_state":
            return self._on_scene_state(msg)
        with self._lock:
            if kind == "run_start":
                tasks = msg.get("tasks")
                tasks = ([x for x in tasks if _int(x) is not None][:10000]
                         if isinstance(tasks, list) else None)
                self._run = {"run_id": _text(msg.get("run_id"), 200),
                             "benchmark": _text(msg.get("benchmark"), MAX_NAME),
                             "policy": _text(msg.get("policy"), 500),
                             "tasks": len(tasks) if tasks is not None else None}
                self._run_end = None
                self._episode = None
                self._scene = self._scene_qpos = None
            elif kind == "episode_start":
                self._episode = {
                    "task_id": _int(msg.get("task_id")), "trial": _int(msg.get("trial")),
                    "seed": _int(msg.get("seed"), -(2**63), 2**64),
                    "instruction": _text(msg.get("instruction")),
                    "max_steps": _int(msg.get("max_steps")),
                    "max_wall_s": _num(msg.get("max_wall_s")), "ended": None}
                # The monitor resets step and refused here; so does the page until a state.
                self._state = None
                self._command = None
            elif kind == "episode_end":
                rec = _record(msg.get("record"))
                if rec is None:
                    return
                # A replay after a reconnect sends the last episode_end again.
                if not (self._episodes and self._episodes[-1] == rec):
                    self._episodes.append(rec)
                if self._episode is not None and self._episode["task_id"] == rec["task_id"] \
                        and self._episode["trial"] == rec["trial"]:
                    self._episode["ended"] = rec
            elif kind == "run_end":
                sm = msg.get("summary")
                sm = sm if isinstance(sm, dict) else None
                self._run_end = {
                    "interrupted": _bool(msg.get("interrupted")),
                    "micro": _rate(sm.get("micro_success_rate")) if sm else None,
                    "macro": _rate(sm.get("macro_success_rate")) if sm else None}

    # ------------------------------------------------------------- for the page

    def snapshot(self) -> Dict[str, Any]:
        """Everything but the JPEGs; each camera's ``n`` changes with each new frame."""
        with self._lock:
            return {
                "status": self._status, "reason": self._reason, "hello": self._hello,
                "connects": self._connects, "run": self._run, "run_end": self._run_end,
                "episode": dict(self._episode) if self._episode else None,
                "state": dict(self._state) if self._state else None, "command": self._command,
                "episodes": list(self._episodes)[::-1],
                "cameras": [{"name": k, "n": v["n"], "seq": v["seq"], "width": v["width"],
                             "height": v["height"]} for k, v in sorted(self._frames.items())],
                # Whether the world can be drawn (its MJCF comes from /api/model, not here).
                "scene": None if self._scene is None else {
                    k: self._scene[k] for k in ("n", "nq", "task_id", "trial")}}

    def scene(self) -> Optional[Dict[str, Any]]:
        """The episode's world: ``n``, ``xml``, ``nq``, ``task_id``, ``trial``; or ``None``."""
        with self._lock:
            return dict(self._scene) if self._scene is not None else None

    def scene_qpos(self) -> Optional[list]:
        """The world's newest joint positions (``nq`` numbers), or ``None`` before any."""
        with self._lock:
            return list(self._scene_qpos) if self._scene_qpos is not None else None

    def frame(self, camera: str) -> Optional[bytes]:
        """The camera's newest JPEG, as it came from the monitor."""
        with self._lock:
            f = self._frames.get(camera)
            return f["jpeg"] if f else None


class Watcher:
    """The live view of the run a :class:`hiui.bench.run.Launcher` started.

    ``run()`` returns that run's status dict (``None`` before the first); a run with a
    ``monitor`` path gets a :class:`Client`, replaced when the next run starts.
    """

    def __init__(self, run: Callable[[], Optional[Dict[str, Any]]]) -> None:
        self._run = run
        self._lock = threading.Lock()
        self._client: Optional[Client] = None
        self._key: Optional[str] = None

    def client(self) -> Optional[Client]:
        run = self._run()
        if run is None or not run.get("monitor"):
            return None
        key = f"{run.get('id')}|{run['monitor']}"
        with self._lock:
            if key != self._key:
                if self._client is not None:
                    self._client.close(0.5)
                pid = run.get("id")
                self._client = Client(run["monitor"], alive=lambda: self._going(pid)).start()
                self._key = key
            return self._client

    def _going(self, run_id: Any) -> bool:
        run = self._run()
        return bool(run and run.get("id") == run_id and run.get("state") != "ended")

    def snapshot(self) -> Dict[str, Any]:
        run = self._run()
        if run is None:
            return {"status": "none"}
        if not run.get("monitor"):
            # hibench does not take --monitor: the run has no live data.
            return {"status": "unavailable", "reason": "no_monitor", "run_id": run.get("id")}
        c = self.client()
        assert c is not None
        return {**c.snapshot(), "run_id": run.get("id")}

    def frame(self, camera: str) -> Optional[bytes]:
        c = self.client()
        return c.frame(camera) if c is not None else None

    def scene(self) -> Optional[Dict[str, Any]]:
        c = self.client() if self._run() is not None else None
        return c.scene() if c is not None else None

    def scene_qpos(self) -> Optional[list]:
        c = self.client() if self._run() is not None else None
        return c.scene_qpos() if c is not None else None

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()


def register(app: Any, watcher: Optional[Watcher]) -> None:
    """``GET /api/bench/live`` (the live view of the run started here, without pictures) and
    ``GET /api/bench/live/frames/{camera}`` (that camera's newest JPEG, as the monitor sent it).

    Read-only, so the same rule as the rest of the Bench page: with accounts, a login.
    """
    from fastapi import HTTPException
    from fastapi.responses import Response

    @app.get("/api/bench/live")
    def live():
        if watcher is None:
            return {"status": "none"}
        return watcher.snapshot()

    @app.get("/api/bench/live/frames/{camera}")
    def live_frame(camera: str):
        jpeg = watcher.frame(camera) if watcher is not None else None
        if jpeg is None:
            raise HTTPException(404, f"no live frame from camera {camera!r}")
        return Response(jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store",
                                 "X-Content-Type-Options": "nosniff"})
