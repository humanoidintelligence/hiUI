"""examples/benchmark/hibench_policy.py's read_actions, in the hibench env (it imports hibench)."""

import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

POLICY = Path(__file__).resolve().parents[1] / "examples" / "benchmark" / "hibench_policy.py"
PYTHON = os.environ.get("HIUI_TEST_HIBENCH_PYTHON") or shutil.which("hibench-python") or ""

CHECK = textwrap.dedent("""
    import importlib.util, json, sys
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("hp", sys.argv[1])
    hp = importlib.util.module_from_spec(spec); spec.loader.exec_module(hp)
    d = Path(sys.argv[2])
    out = {}
    for name in sorted(p.name for p in d.iterdir()):
        out[name] = hp.read_actions(d / name, "ab01")
    out["missing"] = hp.read_actions(d / "nope.json", "ab01")
    print(json.dumps(out))
""")


def test_read_actions(tmp_path):
    if not Path(PYTHON).is_file():
        pytest.skip("no hibench env")
    r = subprocess.run([PYTHON, "-c", "import hibench"], capture_output=True)
    if r.returncode:
        pytest.skip("hibench does not import")
    files = {
        "ok.json": {"episode": "ab01", "agent_actions": 3,
                    "agent_actions_by_via": {"page": 2, "mcp": 1}},
        "no_via.json": {"episode": "ab01", "agent_actions": 4},
        "other_episode.json": {"episode": "ff00", "agent_actions": 3},
        "bad_count.json": {"episode": "ab01", "agent_actions": True},
        "bad_via.json": {"episode": "ab01", "agent_actions": 1,
                         "agent_actions_by_via": {"page": -1, "mcp": 1}},
    }
    for name, data in files.items():
        (tmp_path / name).write_text(json.dumps(data))
    (tmp_path / "broken.json").write_text('{"episode": "ab01", "agent_')
    r = subprocess.run([PYTHON, "-c", CHECK, str(POLICY), str(tmp_path)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["ok.json"] == {"agent_actions": 3, "agent_actions_by_via": {"page": 2, "mcp": 1}}
    assert got["no_via.json"] == {"agent_actions": 4}
    assert got["other_episode.json"] == {} and got["bad_count.json"] == {}
    assert got["bad_via.json"] == {"agent_actions": 1, "agent_actions_by_via": {"mcp": 1}}
    assert got["broken.json"] == {} and got["missing"] == {}
