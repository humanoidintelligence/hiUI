"""A stand-in for hiRobot's live monitor (``hirobot.record.live``), in the format of its
``docs/live.md``: an AF_UNIX stream socket, one JSON object per line, ``hello`` first, then the
last ``run_start`` / ``episode_start`` (and ``episode_end`` / ``run_end`` after them) again.

Used by tests/test_benchlive.py, and by tests/fake_hibench.py when ``run`` gets ``--monitor``
and ``FAKE_HIBENCH_LIVE`` is set (``play`` sends a run with camera pictures, for a browser).
"""

import base64
import json
import os
import socket
import threading
import time

# The smallest well-formed JPEG is not needed: the client only checks the SOI marker.
TINY_JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 16 + b"\xff\xd9"


class FakeMonitor:
    def __init__(self, path, max_clients=4, heartbeat_s=1.0, hello=True, force_sensors=None,
                 tactile_full=False):
        self.path = str(path)
        self.max_clients = max_clients
        self.heartbeat_s = heartbeat_s
        self.hello = hello
        self.force_sensors = force_sensors   # hello.force_sensors, as the monitor sends them
        self.tactile_full = tactile_full
        self._lock = threading.Lock()
        self._clients = {}           # socket -> time of the last message sent to it
        self._replay = {}            # run_start, episode_start, episode_end, run_end
        self._closed = threading.Event()
        self.accepted = 0
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if os.path.exists(self.path):
            os.unlink(self.path)
        self._srv.bind(self.path)
        self._srv.listen(8)
        threading.Thread(target=self._accept, daemon=True).start()
        if heartbeat_s:
            threading.Thread(target=self._beat, daemon=True).start()

    # -------------------------------------------------------------- serving

    def _msg(self, type_, **fields):
        return (json.dumps({"type": type_, "t": time.time(), **fields}) + "\n").encode()

    def _accept(self):
        while not self._closed.is_set():
            try:
                c, _ = self._srv.accept()
            except OSError:
                return
            self.accepted += 1
            with self._lock:
                if len(self._clients) >= self.max_clients:
                    c.close()   # as the monitor does: no hello, EOF at once
                    continue
                if self.hello:
                    out = [self._msg("hello", version=1, hirobot="0.0.16", robot="fake",
                                     opts={"max_clients": self.max_clients,
                                          "heartbeat_s": self.heartbeat_s,
                                          "tactile_full": self.tactile_full},
                                    **({"force_sensors": self.force_sensors}
                                       if self.force_sensors is not None else {}))]
                    for k in ("run_start", "episode_start", "episode_end", "run_end"):
                        if k in self._replay:
                            out.append(self._replay[k])
                    try:
                        c.sendall(b"".join(out))
                    except OSError:
                        c.close()
                        continue
                self._clients[c] = time.monotonic()

    def _beat(self):
        while not self._closed.wait(0.05):
            now = time.monotonic()
            with self._lock:
                late = [c for c, t in self._clients.items() if now - t >= self.heartbeat_s]
            for c in late:
                self._send_to(c, self._msg("heartbeat"))

    def _send_to(self, c, data):
        with self._lock:
            if c not in self._clients:
                return
            try:
                c.sendall(data)
                self._clients[c] = time.monotonic()
            except OSError:
                self._clients.pop(c, None)
                c.close()

    def raw(self, data):
        """Send bytes as they are to every client."""
        with self._lock:
            clients = list(self._clients)
        for c in clients:
            self._send_to(c, data)

    def send(self, kind, **fields):
        self.raw(self._msg(kind, **fields))

    def event(self, kind, **fields):
        data = self._msg("event", kind=kind, **fields)
        with self._lock:
            if kind == "run_start":
                self._replay = {"run_start": data}
            elif kind == "episode_start":
                self._replay.pop("episode_end", None)
                self._replay["episode_start"] = data
            elif kind in ("episode_end", "run_end"):
                self._replay[kind] = data
        self.raw(data)

    def frame(self, camera, jpeg, seq=0, size=(320, 240)):
        self.send("frame", camera=camera, seq=seq, width=size[0], height=size[1],
                  encoded_width=size[0], encoded_height=size[1],
                  jpeg=base64.b64encode(jpeg).decode())

    def drop_clients(self):
        """Close every connection; the socket stays (the client should connect again)."""
        with self._lock:
            clients, self._clients = list(self._clients), {}
        for c in clients:
            c.close()

    @property
    def clients(self):
        with self._lock:
            return len(self._clients)

    def close(self):
        self._closed.set()
        self.drop_clients()
        self._srv.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass


def _picture(camera, i):
    """A generated 320x240 JPEG (needs numpy and opencv); a moving disc and a frame count."""
    import cv2
    import numpy as np
    img = np.zeros((240, 320, 3), np.uint8)
    img[:] = (40, 60, 90) if camera == "front" else (70, 50, 40)
    x = int(160 + 110 * np.sin(i / 8.0))
    cv2.circle(img, (x, 130), 28, (60, 200, 240), -1)
    cv2.rectangle(img, (20, 190), (300, 205), (200, 200, 200), -1)
    cv2.putText(img, f"{camera} {i}", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return jpg.tobytes()


def play(path, benchmark, policy, tasks=(0, 1), trials=2, steps=60, hz=10.0, frames=True,
         stopped=None, on_episode=None):
    """A run on ``path``: run_start, then per episode episode_start, states, two cameras' frames
    and commands (one refused every 25 steps), episode_end; run_end. ``stopped()`` interrupts."""
    mon = FakeMonitor(path)
    stopped = stopped or (lambda: False)
    try:
        mon.event("run_start", run_id="fake:now", benchmark=benchmark, policy=policy,
                  tasks=list(tasks), meta={"host": "fake"})
        n = 0
        for task in tasks:
            for trial in range(trials):
                instr = f"move the cube to the {'left' if task % 2 else 'right'} bin"
                mon.event("episode_start", task_id=task, trial=trial, seed=trial,
                          instruction=instr, max_steps=steps, max_wall_s=None)
                refused = 0
                for step in range(1, steps + 1):
                    if stopped():
                        mon.event("run_end", summary=None, interrupted=True)
                        return False
                    n += 1
                    if step % 25 == 0:
                        refused += 1
                        mon.send("command", robot_t=n / hz, call="send_action", accepted=False,
                                 reason="outside the joint envelope", step=step - refused,
                                 refused=refused, action=None)
                    mon.send("state", robot="fake", step=step - refused, refused=refused,
                             joint_pos={"j1": step / steps})
                    for cam in ("front", "wrist") if frames else ():
                        mon.frame(cam, _picture(cam, n), seq=n)
                    time.sleep(1.0 / hz)
                success = (task + trial) % 3 != 2
                rec = {"task_id": task, "trial": trial, "seed": trial, "success": success,
                       "ended": "success" if success else "max_steps", "steps": steps,
                       "wall_s": steps / hz, "reward": 1.0 if success else 0.0, "error": None}
                if on_episode:
                    on_episode(rec)
                mon.event("episode_end", record=rec)
        mon.event("run_end", summary={"micro_success_rate": 0.75, "macro_success_rate": 0.75},
                  interrupted=False)
        time.sleep(0.5)
        return True
    finally:
        mon.close()
