"""A stand-in for hiRobot's MCP server as the ``hiui_agent`` policy serves it (tests only).

Streamable HTTP on 127.0.0.1, bearer token, SSE replies with an ``mcp-session-id``, tools
``describe_robot``, ``get_observation``, ``move_to_pose``, ``send_actions``, ``hold``, ``stop``.
One arm ``eef`` that moves where it is told (``robot="arm"``; see ``__init__`` for the joint,
base and motion-latent robots); the episode ends (``EPISODE_OVER``) after ``budget`` action
steps. ``calls`` records every tool call; ``move_s`` makes a move take time.
"""

import json
import math
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeMcp:
    def __init__(self, token, budget=40, move_s=0.0, cartesian=True, robot="arm", ignored=()):
        self.token = token
        self.budget = budget
        self.move_s = move_s
        self.steps = 0
        self.pose = [0.4, 0.0, 0.3, 0.0, 0.0, 0.0, 1.0]
        self.grip = 1.0
        self.grip_stop = None
        self.calls = []
        self.sessions = set()
        self.stops = 0
        self.cartesian = cartesian
        # ignored: joints the position mode drops (hiRobot 3861f12 ``action_mode_info.<mode>.
        # ignored_joints``; LocoManiLab's G1 under amo: the legs and waist, the WBC's).
        self.ignored = list(ignored)
        # "arm": the one-arm robot above. "joints": two joints in position mode (a turning
        # j1 and a sliding finger), each moving at most MAX_DQ a step, as hiBench's reach.
        # "base": VLN-CE's point agent (base_velocity only, no joints, a base pose).
        # "latent": a motion-latent suite (no buttons).
        # "libero", "robocasa": shaped as hiBench's real describe and observation on those suites
        # (read over MCP by hiBench on 2026-12-17): LIBERO's joint_pos is an
        # 8-number model state (a list, not joint angles); RoboCasa's GR1 has 29 named joints in
        # position mode and no end effector. "robodojo": hiBench's RoboDojo (read over MCP by
        # hiUI on 2026-12-21): two X5 arms, 12 named joints in position mode with no limits,
        # two end effector poses and grippers, no move_to_pose.
        self.robot = robot
        self.q = ({f"j{i}": 0.0 for i in range(29)} if robot == "robocasa"
                  else {f"{a}_joint{i}": 0.0 for a in ("left", "right") for i in range(1, 7)}
                  if robot == "robodojo" else {"j1": 0.0, "finger": 0.01})
        self.grips = {"left": 1.0, "right": 1.0}
        self.base = [0.0, 0.0, 0.0]   # x, y, yaw
        self.hz = 10
        self._lock = threading.Lock()
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                fake._handle(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def over(self):
        return self.steps >= self.budget

    MAX_DQ = 0.02

    def _obs(self):
        if self.robot in ("joints", "robocasa"):
            obs = {"joint_pos": dict(self.q)}
        elif self.robot == "robodojo":
            obs = {"joint_pos": dict(self.q), "gripper": dict(self.grips),
                   "ee_poses": {"left": [-0.3, -0.35, 0.92, 0.0, 0.0, 0.707, 0.707],
                                "right": [0.3, -0.35, 0.92, 0.0, 0.0, 0.707, 0.707]},
                   "instruction": "Stack the three bowls together.",
                   "extra": {"qpos": [0.0] * 14, "detailed_instruction": "## Description"}}
        elif self.robot == "libero":
            obs = {"joint_pos": [0.45, -0.01, 0.26, 3.1, 0.0, -0.1, 0.02, -0.02],
                   "ee_poses": {"eef": list(self.pose)}, "gripper": {"eef": self.grip},
                   "extra": {"arm_joint_pos": [0.0] * 7}}
        elif self.robot == "base":
            x, y, yaw = self.base
            obs = {"base_position": [x, y, 0.0],
                   "base_orientation": [0.0, 0.0, math.sin(yaw / 2), math.cos(yaw / 2)]}
        elif self.robot == "latent":
            obs = {"joint_pos": {"j1": 0.0}}
        else:
            obs = {"joint_pos": {"j1": 0.0}, "ee_poses": {"eef": list(self.pose)},
                   "gripper": {"eef": self.grip}}
        return {"observation": obs, "done": self.over, "success": False}

    def _describe(self):
        tools = ["describe_robot", "get_observation", "send_actions", "hold", "stop"]
        if self.robot == "joints":
            return {"name": "fake-joints", "kind": "arm", "control_hz": self.hz,
                    "action_modes": ["position"], "tools": tools, "max_steps": 5,
                    "joints": [{"name": "j1", "position_limit": [-1.0, 1.0], "drive": "position"},
                               {"name": "finger", "position_limit": [0.0, 0.04],
                                "drive": "position"}]}
        if self.robot == "base":
            return {"name": "fake-vln", "kind": "humanoid", "control_hz": 1,
                    "action_modes": ["base_velocity"], "tools": tools, "max_steps": 5,
                    "joints": []}
        if self.robot == "libero":
            return {"name": "libero-panda", "kind": "arm", "control_hz": 20,
                    "action_modes": ["cartesian_delta", "cartesian"],
                    "tools": tools + ["move_to_pose", "get_robot_status"], "max_steps": 5,
                    "end_effectors": [{"name": "eef", "has_gripper": True}],
                    "joints": [{"name": f"joint{i}", "position_limit": [-2.9, 2.9]}
                               for i in range(1, 8)]}
        if self.robot == "robocasa":
            return {"name": "robocasa-gr1-arms-waist", "kind": "arm", "control_hz": 20,
                    "action_modes": ["position"], "tools": tools, "max_steps": 5,
                    "end_effectors": [],
                    "joints": [{"name": k, "position_limit": [-1.0, 1.0]} for k in self.q],
                    **({"action_mode_info": {"position": {"ignored_joints": self.ignored}}}
                       if self.ignored else {})}
        if self.robot == "robodojo":
            return {"name": "robodojo-dual-x5", "kind": "arm", "control_hz": 25,
                    "action_modes": ["position"], "tools": tools + ["get_robot_status"],
                    "max_steps": 10, "floating_base": False,
                    "end_effectors": [{"name": a, "has_gripper": True} for a in ("left", "right")],
                    "joints": [{"name": k, "position_limit": None, "torque_limit": None,
                                "drive": "position"} for k in self.q]}
        if self.robot == "latent":
            return {"name": "fake-dojo", "kind": "humanoid", "control_hz": 50,
                    "action_modes": ["motion_latent"], "tools": tools, "max_steps": 5,
                    "joints": [{"name": "j1", "position_limit": [-1.0, 1.0]}]}
        return {"name": "fake-arm", "kind": "arm", "control_hz": 10,
                "action_modes": ["cartesian_delta"] + (["cartesian"] if self.cartesian else []),
                "tools": tools + (["move_to_pose"] if self.cartesian else []), "max_steps": 5}

    def _step(self, a):
        if self.robot in ("joints", "robocasa", "robodojo"):
            assert a["mode"] == "position", a
            for k, v in a["joint_target"].items():
                d = max(-self.MAX_DQ, min(self.MAX_DQ, v - self.q[k]))
                self.q[k] += d
            for k, g in (a.get("gripper") or {}).items():   # RoboDojo: absolute openings
                self.grips[k] = g
        elif self.robot == "base":
            assert a["mode"] == "base_velocity", a
            vx, vy, wz = a["base_velocity"]
            x, y, yaw = self.base
            dt = 1.0   # control_hz 1
            self.base = [x + (vx * math.cos(yaw) - vy * math.sin(yaw)) * dt,
                         y + (vx * math.sin(yaw) + vy * math.cos(yaw)) * dt, yaw + wz * dt]
        else:
            # grip_stop: where the fingers stop closing (an object in the hand), None: none.
            g = a["gripper"]["eef"]
            self.grip = g if self.grip_stop is None else max(g, self.grip_stop)

    def _result(self, ok=True, code="OK", message="", data=None):
        return {"content": [{"type": "text", "text": "x"}], "isError": not ok,
                "structuredContent": {"ok": ok, "code": code, "message": message,
                                      "data": data or {}, "frames": {}}}

    def _over(self, **extra):
        return self._result(False, "EPISODE_OVER", "EpisodeOver: max_steps",
                            {"reason": "max_steps", **extra})

    def tool(self, name, args):
        self.calls.append((name, args))
        if name == "describe_robot":
            return self._result(data=self._describe())
        if name == "get_observation":
            return self._result(data=self._obs())
        if name in ("hold", "stop"):
            if name == "stop":
                self.stops += 1
            return self._result(data={"held": True})
        if name == "send_actions":
            if self.over:
                return self._over(sent=0)
            for a in args["actions"]:
                if self.over:
                    return self._over(sent=0)
                self.steps += 1
                self._step(a)
            return self._result(data={"sent": len(args["actions"]), "stopped": "done",
                                      **self._obs()})
        if name == "move_to_pose":
            if self.over:
                return self._over(ticks=0)
            stops = self.stops
            t0 = time.monotonic()
            while time.monotonic() - t0 < self.move_s:
                if self.stops != stops:
                    return self._result(data={"reached": False, "stopped": "stop", **self._obs()})
                time.sleep(0.01)
            self.steps += 5
            self.pose = list(args["targets"]["eef"])
            return self._result(data={"reached": True, "stopped": "reached",
                                      "errors": {"eef": {"position_m": 0.001}}, **self._obs()})
        return self._result(False, "INVALID_INPUT", f"unknown tool {name}")

    def _handle(self, h):
        if h.headers.get("Authorization") != "Bearer " + self.token:
            h.send_response(401)
            h.end_headers()
            h.wfile.write(b'{"error":"unauthorized"}')
            return
        msg = json.loads(h.rfile.read(int(h.headers["Content-Length"])))
        sid = h.headers.get("mcp-session-id")
        if msg.get("method") == "initialize":
            sid = f"s{len(self.sessions)}"
            self.sessions.add(sid)
            result = {"protocolVersion": "2025-06-18", "capabilities": {},
                      "serverInfo": {"name": "fake", "version": "0"}}
        elif sid not in self.sessions:
            h.send_response(400)
            h.end_headers()
            return
        elif "id" not in msg:
            h.send_response(202)
            h.send_header("mcp-session-id", sid)
            h.end_headers()
            return
        elif msg["method"] == "tools/call":
            p = msg["params"]
            result = self.tool(p["name"], p.get("arguments") or {})
        else:
            result = {}
        body = ("event: message\r\ndata: " + json.dumps(
            {"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\r\n\r\n").encode()
        h.send_response(200)
        h.send_header("content-type", "text/event-stream")
        h.send_header("mcp-session-id", sid)
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)
