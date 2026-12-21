"""A stand-in for the ``hibench`` command (hiui.bench.run's tests): ``setup``, ``list``,
``run --help`` and ``run``. Set ``FAKE_HIBENCH_DIR`` to where it writes what it was called with.

``run`` writes an episode log the Bench page can read, one episode every
``FAKE_HIBENCH_STEP_S`` seconds; on SIGINT it prints ``interrupted`` and exits 130, unless
``FAKE_HIBENCH_IGNORE_INT`` is set (then only SIGTERM / SIGKILL end it).

With ``--policy ...:HiUiAgentPolicy`` and ``HIUI_BENCH_LINK`` set, ``run`` serves a fake MCP
per episode through the link directory instead (``agent`` below).

With ``FAKE_HIBENCH_LIVE`` set and ``--monitor PATH`` given, ``run`` serves a fake live monitor
there instead (tests/fake_monitor.py ``play``): ``FAKE_HIBENCH_LIVE`` tasks of 2 trials,
``FAKE_HIBENCH_LIVE_STEPS`` steps (default 60) at 10 Hz, two cameras' generated JPEGs (numpy and
opencv) unless ``FAKE_HIBENCH_LIVE_FRAMES=0``.
"""

import json
import os
import secrets
import signal
import sys
import time

HERE = os.environ.get("FAKE_HIBENCH_DIR", ".")


def setup():
    prefix = os.path.join(HERE, "env_reach2")
    report = {"tool": "hibench setup", "schema": 1, "mode": "check", "ready": False,
              "home": HERE, "system": [],
              "targets": [
                  # hiBench's report (feat/monitor): ``path`` is the prefix, ``python`` is null
                  # until the environment is built; there is no ``prefix`` field.
                  {"target": "reach2", "kind": "suite", "ready": True, "path": prefix,
                   "python": os.path.join(prefix, "bin", "python"), "items": []},
                  {"target": "libero", "kind": "suite", "ready": False,
                   "path": os.path.join(HERE, "env_libero"), "python": None, "items": []}]}
    if os.environ.get("FAKE_HIBENCH_LIBERO_READY"):   # libero built, in the reach2 env
        report["targets"][1].update(ready=True, path=prefix,
                                    python=os.path.join(prefix, "bin", "python"))
        report["targets"].append(
            {"target": "robodojo", "kind": "suite", "ready": False, "path": prefix,
             "python": os.path.join(prefix, "bin", "python"),
             "items": [{"kind": "manual", "name": "robodojo-root", "required": True,
                        "status": "missing", "reason": "a step for you to do"},
                       {"kind": "smoke", "name": "smoke", "required": False,
                        "status": "unknown", "reason": "not run"}]})
    print(json.dumps(report))
    return 1


def run(argv):
    if "--help" in argv:
        print("usage: hibench run benchmark --policy P"
              + (" [--monitor PATH]" if os.environ.get("FAKE_HIBENCH_MONITOR") else ""))
        return 0
    with open(os.path.join(HERE, "argv.json"), "w") as f:
        json.dump({"argv": argv, "cwd": os.getcwd(), "MUJOCO_GL": os.environ.get("MUJOCO_GL"),
                   "token": os.environ.get("HIUI_BENCH_TOKEN")}, f)
    out = argv[argv.index("--out") + 1]
    log = out[:-len(".json")] + ".episodes.jsonl"
    stopped = []

    def on_int(*_):
        stopped.append(True)

    if os.environ.get("FAKE_HIBENCH_IGNORE_INT"):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    else:
        signal.signal(signal.SIGINT, on_int)
    meta = {"schema_version": 1, "spec": {"benchmark": argv[0], "policy": "idle", "trials": 2},
            "task_ids": [0], "suite_task_ids": [0], "host": "fake", "started": "now"}
    step = float(os.environ.get("FAKE_HIBENCH_STEP_S", "0.05"))
    policy = argv[argv.index("--policy") + 1] if "--policy" in argv else ""
    if "HiUiAgentPolicy" in policy and os.environ.get("HIUI_BENCH_LINK"):
        return agent(argv, out, log, meta, stopped)
    if "--monitor" in argv and os.environ.get("FAKE_HIBENCH_LIVE"):
        return live(argv, out, log, meta, stopped)
    with open(log, "w") as f:
        f.write(json.dumps({"header": meta}) + "\n")
        for trial in range(2):
            print(f"task 0 trial {trial} running", flush=True)
            t0 = time.time()
            while time.time() - t0 < step and not stopped:
                time.sleep(0.01)
            if stopped:
                print("interrupted", flush=True)
                return 130
            f.write(json.dumps({"task_id": 0, "trial": trial, "seed": trial, "success": True,
                                "ended": "success", "steps": 3}) + "\n")
            f.flush()
    with open(out, "w") as f:
        json.dump({"benchmark": argv[0], "per_task": [], "meta": meta}, f)
    print("done", flush=True)
    return 0


def live(argv, out, log, meta, stopped):
    """``run`` with a fake monitor at ``--monitor``: episodes go to the log as they end."""
    from fake_monitor import play   # next to this file, which is on sys.path

    tasks = list(range(max(int(os.environ["FAKE_HIBENCH_LIVE"]), 1)))
    steps = int(os.environ.get("FAKE_HIBENCH_LIVE_STEPS", "60"))
    frames = os.environ.get("FAKE_HIBENCH_LIVE_FRAMES") != "0"
    meta = {**meta, "task_ids": tasks, "suite_task_ids": tasks}
    with open(log, "w") as f:
        f.write(json.dumps({"header": meta}) + "\n")

        def on_episode(rec):
            f.write(json.dumps(rec) + "\n")
            f.flush()
            print(f"task {rec['task_id']} trial {rec['trial']}: {rec['ended']}", flush=True)

        done = play(argv[argv.index("--monitor") + 1], argv[0], "idle", tasks=tasks,
                    trials=2, steps=steps, hz=10.0, frames=frames,
                    stopped=lambda: bool(stopped), on_episode=on_episode)
    if not done:
        print("interrupted", flush=True)
        return 130
    with open(out, "w") as f:
        json.dump({"benchmark": argv[0], "per_task": [], "meta": meta}, f)
    print("done", flush=True)
    return 0


def agent(argv, out, log, meta, stopped):
    """``run`` with the ``hiui_agent`` policy: each of 2 trials serves a fake MCP (one arm
    ``eef`` with a gripper, or ``FAKE_HIBENCH_ROBOT``) through the link directory, as examples/benchmark/hibench_policy.py
    does, until hiUI replies, the MCP's step budget runs out or ``FAKE_HIBENCH_WAIT_S`` passes."""
    from fake_mcp import FakeMcp   # next to this file, which is on sys.path

    link = os.environ["HIUI_BENCH_LINK"]
    token = os.environ["HIUI_BENCH_TOKEN"]
    wait_s = float(os.environ.get("FAKE_HIBENCH_WAIT_S", "60"))
    budget = int(os.environ.get("FAKE_HIBENCH_AGENT_STEPS", "40"))
    # The robot the fake MCP serves (see FakeMcp): arm, joints, base or latent.
    robot = os.environ.get("FAKE_HIBENCH_ROBOT", "arm")

    def put(name, data):
        tmp = os.path.join(link, f".{name}.tmp")
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, os.path.join(link, name))

    def reply(eid):
        try:
            with open(os.path.join(link, "reply.json")) as f:
                r = json.load(f)
        except (OSError, ValueError):
            return None
        return r if r.get("episode") == eid else None

    with open(log, "w") as f:
        f.write(json.dumps({"header": meta}) + "\n")
        for trial in range(2):
            eid = secrets.token_hex(8)
            info = {"v": 1, "id": eid, "benchmark": argv[0], "task_id": 0, "trial": trial,
                    "seed": trial, "instruction": "put the cube in the bowl", "max_steps": budget,
                    "max_wall_s": None, "wait_s": wait_s, "simulated": True, "pid": os.getpid()}
            mcp = FakeMcp(token, budget=budget, move_s=0.3, robot=robot)
            put("episode.json", {**info, "url": mcp.url, "state": "open", "t": time.time()})
            print(f"task 0 trial {trial}: serving", flush=True)
            t0, r, end = time.time(), None, "idle"
            while not stopped:
                time.sleep(0.1)
                r = reply(eid)
                if r is not None:
                    end = r["kind"]
                    break
                if mcp.over:
                    end = "done"
                    break
                if time.time() - t0 >= wait_s:
                    break
            put("episode.json", {**info, "url": None, "state": "closed", "reason": end,
                                 "t": time.time()})
            mcp.close()
            if stopped:
                print("interrupted", flush=True)
                return 130
            ok = r.get("success") if r and end == "finish" else None
            f.write(json.dumps({"task_id": 0, "trial": trial, "seed": trial, "success": False,
                                "ended": "policy_returned", "steps": mcp.steps,
                                "self_success": ok, "self_summary": f"fake: {end}",
                                "self_metrics": {"end": end, "commands": len(mcp.calls)}})
                    + "\n")
            f.flush()
            print(f"task 0 trial {trial}: {end}", flush=True)
    with open(out, "w") as f:
        json.dump({"benchmark": argv[0], "per_task": [], "meta": meta}, f)
    print("done", flush=True)
    return 0


def main(argv):
    if argv[:2] == ["-m", "hibench.cli"]:   # called as <prefix>/bin/python -m hibench.cli
        argv = argv[2:]
    cmd = argv[0] if argv else ""
    if cmd == "setup":
        return setup()
    if cmd == "list":
        print("libero\nlocomanilab\nreach\nreach2\nrobodojo")
        return 0
    if cmd == "run":
        return run(argv[1:])
    if cmd == "--help":
        print("usage: hibench {list,tasks,run,setup"
              + (",describe" if os.environ.get("FAKE_HIBENCH_DESCRIBE") else "") + "} ...")
        return 0
    if cmd == "tasks":
        return tasks(argv[1:])
    if cmd == "describe" and os.environ.get("FAKE_HIBENCH_DESCRIBE"):
        return describe(argv[1:])
    return 2


def _variant(argv):
    return next((argv[i + 1].split("=", 1)[1] for i, a in enumerate(argv)
                 if a in ("-o", "--option") and i + 1 < len(argv)), None)


def tasks(argv):
    """``hibench tasks <suite> [-o k=v]``, in hiBench's text format; libero ``-o suite=libero_10``
    gives other tasks."""
    if argv[0] not in ("libero", "robodojo", "locomanilab"):
        return 2
    other = _variant(argv) not in (None, "libero_spatial", "sonic")
    for i in range(3):
        name = f"{argv[0]}_{'b' if other else 'a'}{i}"
        print(f"{i:4d}  {name:32s} trials=50  max_steps=220   do thing {i} of {argv[0]}")
    return 0


def describe(argv):
    """``hibench describe <suite> --json`` (schema 1, hiBench feat/describe-json), with the
    nulls a suite may have; robodojo is not ready. With ``FAKE_HIBENCH_TRACKS`` it takes
    ``--track agent`` as hiBench feat/agent-track (c0c4ba2) does: 3x ``max_steps``, ``track``,
    ``--track agent`` in ``one_episode`` and ``tracks`` either way; without it, ``--track`` is
    refused (exit 2) like an older hibench's argparse."""
    with open(os.path.join(HERE, "describe_calls.txt"), "a") as f:
        f.write(" ".join(argv) + "\n")
    track = None
    if "--track" in argv:
        if not os.environ.get("FAKE_HIBENCH_TRACKS"):
            print("hibench: error: unrecognized arguments: --track", file=sys.stderr)
            return 2
        i = argv.index("--track")
        track, argv = argv[i + 1], argv[:i] + argv[i + 2:]
    if os.environ.get("FAKE_HIBENCH_TRACKS"):
        return _tracked(argv, track)
    return _describe(argv)


def _tracked(argv, track):
    """``_describe``'s output with hiBench's tracks applied."""
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = _describe(argv)
    d = json.loads(buf.getvalue())
    for s in d.get("suites") or [d]:
        s["tracks"] = {"standard": {"step_factor": 1}, "agent": {"step_factor": 3}}
        if track == "agent":
            s["track"] = "agent"
            s["one_episode"] = list(s["one_episode"]) + ["--track", "agent"]
            for t in s["tasks"]:
                t["max_steps"] = 3 * (t.get("max_steps") or 220)
        else:
            for t in s["tasks"]:
                t["max_steps"] = t.get("max_steps") or 220
    print(json.dumps(d))
    return code


def _describe(argv):
    suite = argv[0]
    py = os.path.join(HERE, "env_reach2", "bin", "python")
    data = os.environ.get("FAKE_HIBENCH_DESCRIBE_DATA")
    if data:
        # The real output (tests/data, hiBench ebc67e1), with -o <option>=<v> applied as
        # hibench does: current, and for locomanilab's wbc the robot's action modes. Its
        # python is the fake's own env, so a start runs this fake.
        with open(os.path.join(data, f"describe_{suite}.json")) as f:
            d = json.load(f)
        s = d["suites"][0]
        v = _variant(argv)
        if v and s.get("variants"):
            s["variants"]["current"] = v
            modes = {"sonic": ["motion_latent"], "heft": ["motion_clip"],
                     "amo": ["base_velocity", "position"]}
            if suite == "locomanilab":
                s["robot"]["action_modes"] = modes[v]
                s["robot"]["name"] = f"locomanilab-g1-{v}"
        if suite == "robodojo" and "cartesian=true" in argv:
            # FAKE_HIBENCH_CARTESIAN: a hibench with RoboDojo's cartesian option (the
            # modes it adds); without it, the option is accepted and changes nothing.
            if os.environ.get("FAKE_HIBENCH_CARTESIAN"):
                s["robot"]["action_modes"] = ["position", "cartesian", "cartesian_delta"]
            s["options"] = {"cartesian": True}
        if os.environ.get("FAKE_HIBENCH_VARIANT_ROBOTS") and suite == "locomanilab":
            # hiBench 4d5f428: every variant's robot in one call.
            modes = {"sonic": ["motion_latent"], "heft": ["motion_clip"],
                     "amo": ["base_velocity", "position"]}
            s["variants"]["robots"] = {
                w: dict(s["robot"], name=f"locomanilab-g1-{w}", action_modes=m)
                for w, m in modes.items()}
        s["ready"]["python"] = py
        if os.environ.get("FAKE_HIBENCH_ALL_READY"):
            s["ready"].update(ok=True, reason="")
        print(json.dumps(d))
        return 0
    d = {"schema": 1, "suite": suite,
         "robot": {"name": f"{suite}-bot", "kind": "arm", "dofs": None, "end_effectors": None,
                   "cameras": [{"name": "front"}]},
         "simulator": None,
         "tasks": [{"id": 0, "name": "t0", "instruction": None},
                   {"id": 1, "name": "t1", "instruction": "do one", "trials": 5}]
                  # FAKE_HIBENCH_ASSETS (hiBench 8f2592a): task 2's assets are missing.
                  + ([{"id": 2, "name": "t2", "instruction": "no assets", "assets": False}]
                     if os.environ.get("FAKE_HIBENCH_ASSETS") else []),
         "trials": 3,
         "ready": ({"ok": False, "reason": "manual step robodojo-root", "env": None, "python": None}
                   if suite == "robodojo" else
                   {"ok": True, "reason": None, "env": "hibench-x", "python": py}),
         "one_episode": ["--tasks", "{task}", "--trials", "1", "-o", "first_trial={trial}"],
         "variants": None}
    print(json.dumps(d))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
