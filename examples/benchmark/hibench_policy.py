"""hiBench glue for hiUI's agent panel: a policy whose episodes are driven from hiUI.

Loaded by hiBench by path, in the suite's environment (hiUI is not installed there)::

    hibench run reach --policy <hiUI checkout>/examples/benchmark/hibench_policy.py:HiUiAgentPolicy

hiUI's Bench page starts it that way and sets two environment variables:

- ``HIUI_BENCH_TOKEN``: the bearer token the MCP server requires (never in argv or results);
- ``HIUI_BENCH_LINK``: a 0700 directory. Each episode this policy writes ``episode.json``
  there (the server's url and the task, no token); hiUI writes ``reply.json`` to end it.

Each episode: connect, reset, then :func:`hirobot.mcp.serve_while` serves the evaluator
(tools ``observe`` and ``act``, no ``reset``) on 127.0.0.1 until one of: hiUI's reply
(``finish`` with the agent's verdict, or ``end``), the evaluator's ``done``, or ``wait_s``
seconds without a command. Every tool call runs on this thread, so the evaluator counts and
judges each step. The returned ``SelfReport`` is never scored.

Imports only ``hibench``, ``hirobot.mcp`` (``hirobot[mcp]``, Python 3.10+) and the standard
library. Options: ``-p wait_s=300``, ``-p max_actions=10`` (most steps per ``send_actions``),
and the two hiUI passes so the run spec says how fast its agent panel moves the robot (runs
at other speeds never pool): ``-p ee_speed=0.1`` (arm, m/s) and ``-p gripper_s=0.5`` (one
gripper action, s). This policy only records those two; hiUI moves the robot.

Its ``SelfReport.metrics``: ``end`` (how the episode ended), ``commands`` (accepted
``send_actions`` calls), ``agent_actions`` (the actions hiUI started, from ``actions.json``)
and ``agent_actions_by_via`` (those by source: ``mcp``, an agent's tool calls; ``page``,
clicks by a person or a model driving the page). Both are missing with a hiUI that writes
no such file.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional

from hibench.policy import Policy
from hibench.types import SelfReport

TOKEN_ENV = "HIUI_BENCH_TOKEN"
LINK_ENV = "HIUI_BENCH_LINK"
EPISODE_FILE = "episode.json"
REPLY_FILE = "reply.json"
#: hiUI's count of the agent's actions in the episode, reported as metrics["agent_actions"].
ACTIONS_FILE = "actions.json"
#: Version of episode.json / reply.json.
LINK_VERSION = 1
#: A reply file larger than this is ignored.
REPLY_MAX = 64 * 1024
POLL_S = 0.1
#: After the evaluator reports done: time for the last tool result to reach the client.
DONE_GRACE_S = 1.0


def write_json(path: Path, data: Dict[str, Any]) -> None:
    """Write ``data`` to ``path`` atomically, readable by this user only."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def read_reply(path: Path, episode_id: str) -> Optional[Dict[str, Any]]:
    """hiUI's reply for this episode, or ``None`` (none yet, another episode's, unreadable)."""
    try:
        if path.stat().st_size > REPLY_MAX:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("episode") != episode_id:
        return None
    return data if data.get("kind") in ("finish", "end") else None


def read_actions(path: Path, episode_id: str) -> Dict[str, Any]:
    """The agent's action counts hiUI wrote for this episode: ``agent_actions`` and
    ``agent_actions_by_via`` (``mcp`` / ``page``); empty when there are none (an older hiUI
    writes no such file), it is unreadable, or another episode's."""
    def count(v: Any) -> bool:
        return isinstance(v, int) and not isinstance(v, bool) and v >= 0

    try:
        if path.stat().st_size > REPLY_MAX:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("episode") != episode_id:
        return {}
    if not count(data.get("agent_actions")):
        return {}
    out: Dict[str, Any] = {"agent_actions": data["agent_actions"]}
    by = data.get("agent_actions_by_via")
    if isinstance(by, dict):
        out["agent_actions_by_via"] = {str(k)[:16]: v for k, v in list(by.items())[:8]
                                       if count(v)}
    return out


class HiUiAgentPolicy(Policy):
    """Serve each episode's evaluator over MCP to hiUI's agent panel (see the module doc)."""

    name = "hiui_agent"

    def _option(self, key: str, default: float, lo: float, hi: float) -> float:
        v = self.options.get(key, default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ValueError(f"-p {key}: a number from {lo:g} to {hi:g}, got {v!r}")
        return v

    def setup(self) -> None:
        token = os.environ.get(TOKEN_ENV, "")
        link = os.environ.get(LINK_ENV, "")
        if not token or not link:
            raise RuntimeError(f"{type(self).__name__} runs from hiUI's Bench page: it needs "
                               f"{TOKEN_ENV} and {LINK_ENV} (it never serves without a token)")
        self._token = token
        self._link = Path(link)
        if not self._link.is_dir():
            raise RuntimeError(f"{LINK_ENV}: no such directory: {link}")
        self.wait_s = float(self._option("wait_s", 300.0, 1.0, 86400.0))
        self.max_actions = int(self._option("max_actions", 10, 1, 50))
        # Recorded only (they are in self.options, so in the run spec): hiUI drives with them.
        for key, hi in (("ee_speed", 10.0), ("gripper_s", 60.0)):
            if key in self.options:
                self._option(key, 0.0, 1e-6, hi)

    def rollout(self, robot: Any, episode: Any) -> SelfReport:
        from hirobot.mcp import serve_while

        if not getattr(robot, "simulated", False):
            raise RuntimeError("hiui_agent drives simulated suites only")
        if not hasattr(self, "_token"):
            self.setup()
        robot.connect()
        episode_id = secrets.token_hex(8)
        info: Dict[str, Any] = {
            "v": LINK_VERSION, "id": episode_id, "benchmark": episode.benchmark,
            "task_id": episode.task.task_id, "trial": episode.trial, "seed": episode.seed,
            "instruction": episode.instruction, "max_steps": episode.max_steps,
            "max_wall_s": episode.max_wall_s, "wait_s": self.wait_s, "simulated": True,
            "pid": os.getpid()}
        seen = {"commands": 0, "last": time.monotonic(), "done": False}

        def on_command(record: Any) -> None:   # on this (the policy's) thread, after each call
            seen["commands"] += 1
            seen["last"] = time.monotonic()
            if robot.done:
                seen["done"] = True

        handle = None
        out: Dict[str, Any] = {"end": "error"}
        try:
            robot.reset(episode.seed)
            handle = robot.add_listener(on_command=on_command)

            def work(url: str) -> Dict[str, Any]:
                write_json(self._link / EPISODE_FILE,
                           {**info, "url": url, "state": "open", "t": time.time()})
                t0 = time.monotonic()
                while True:
                    time.sleep(POLL_S)
                    reply = read_reply(self._link / REPLY_FILE, episode_id)
                    if reply is not None:
                        return {"end": reply["kind"], "reply": reply}
                    if seen["done"]:
                        time.sleep(DONE_GRACE_S)
                        return {"end": "done"}
                    if episode.max_wall_s and time.monotonic() - t0 >= episode.max_wall_s:
                        return {"end": "max_wall_s"}
                    if time.monotonic() - seen["last"] >= self.wait_s:
                        return {"end": "idle"}

            out = serve_while(robot, work, token=self._token, tools=["observe", "act"],
                              max_steps=self.max_actions)
        finally:
            if handle is not None:
                handle.remove()
            try:
                write_json(self._link / EPISODE_FILE,
                           {**info, "url": None, "state": "closed", "reason": out["end"],
                            "t": time.time()})
            except OSError:
                pass
            try:
                robot.hold()
            except Exception:  # noqa: BLE001 - the episode is over either way
                pass
            robot.disconnect()
        metrics: Dict[str, Any] = {"end": out["end"], "commands": seen["commands"]}
        metrics.update(read_actions(self._link / ACTIONS_FILE, episode_id))
        reply = out.get("reply") or {}
        if out["end"] == "finish":
            success = reply.get("success")
            summary = reply.get("summary")
            return SelfReport(success=success if isinstance(success, bool) else None,
                              summary=str(summary)[:500] if summary else "finished from hiUI",
                              metrics=metrics)
        why = {"end": "ended from hiUI", "done": "the episode ended",
               "max_wall_s": "the time budget ran out",
               "idle": f"no command for {self.wait_s:g} s"}[out["end"]]
        return SelfReport(success=None, summary=why, metrics=metrics)
