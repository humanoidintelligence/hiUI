"""examples/drive_agent_panel.py without a browser, a server or a model key."""

import json
import runpy
from pathlib import Path

import pytest

DRIVER = runpy.run_path(str(Path(__file__).resolve().parents[1] / "examples"
                            / "drive_agent_panel.py"))


def test_openai_actions():
    oa = DRIVER["openai_action"]
    assert oa({"type": "click", "x": 10, "y": 20}) == (
        "click", {"x": 10, "y": 20, "button": "left", "count": 1})
    assert oa({"type": "double_click", "x": 1, "y": 2})[1]["count"] == 2
    assert oa({"type": "scroll", "x": 5, "y": 6, "scroll_y": 300}) == (
        "scroll", {"x": 5, "y": 6, "dx": 0, "dy": 300})
    assert oa({"type": "keypress", "keys": ["ENTER"]}) == ("keys", {"keys": ["ENTER"]})
    assert oa({"type": "screenshot"}) == ("none", {})
    assert oa({"type": "drag", "path": []}) == ("unsupported", {"what": "drag"})


def test_anthropic_actions():
    aa = DRIVER["anthropic_action"]
    assert aa({"action": "left_click", "coordinate": [100, 200]}) == (
        "click", {"x": 100, "y": 200, "button": "left", "count": 1})
    assert aa({"action": "right_click", "coordinate": [1, 2]})[1]["button"] == "right"
    assert aa({"action": "triple_click", "coordinate": [1, 2]})[1]["count"] == 3
    assert aa({"action": "scroll", "coordinate": [640, 400], "scroll_direction": "down",
               "scroll_amount": 2}) == ("scroll", {"x": 640, "y": 400, "dx": 0, "dy": 200})
    assert aa({"action": "key", "text": "ctrl+a"}) == ("keys", {"keys": ["ctrl", "a"]})
    # A model's long wait is capped: the robot keeps moving while the driver sleeps.
    assert aa({"action": "wait", "duration": 60}) == ("wait", {"s": 10.0})
    assert aa({"action": "screenshot"}) == ("none", {})
    assert aa({"action": "left_click_drag"})[0] == "unsupported"


def test_unsupported_action_raises():
    with pytest.raises(ValueError, match="drag"):
        DRIVER["do"](object(), ("unsupported", {"what": "drag"}))


def test_prune_images_keeps_the_last_ones():
    img = {"type": "image", "source": {"data": "x"}}
    messages = [{"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": str(i), "content": [dict(img)]}]}
        for i in range(5)]
    DRIVER["prune_images"](messages, keep=2)
    kinds = [m["content"][0]["content"][0]["type"] for m in messages]
    assert kinds == ["text", "text", "text", "image", "image"]


def test_compact_state_lists_buttons_as_actions():
    st = {"source": "robot", "robot": "ur5e", "agent_control": True, "allowed": True,
          "error": None, "ee": {"tcp": [0.1, 0.2, 0.3]}, "gripper": {}, "camera": "big",
          "groups": [{"id": "arm:tcp", "title": {"key": "t"}, "buttons": [
              {"kind": "ee", "args": {"ee": "tcp", "d": [0, 0, 0.02]},
               "label": {"key": "agent.btn.ee_up", "args": {"cm": 2}}}]}]}
    out = DRIVER["compact_state"](st)
    assert out["actions"] == [{"group": "arm:tcp", "buttons": [
        {"kind": "ee", "args": {"ee": "tcp", "d": [0, 0, 0.02]}, "label": "agent.btn.ee_up"}]}]
    assert "camera" not in out and "gripper" not in out and "error" not in out
    assert out["ee"] == {"tcp": [0.1, 0.2, 0.3]}


class FakeHiui:
    """The agent API: an action started by a click ends done on the next state poll."""

    def __init__(self):
        self.last, self.calls = None, []

    def state(self):
        return {"running": None, "last": self.last}

    def last_id(self):
        return self.last["id"] if self.last else 0

    def wait_done(self, after, timeout=1.0):
        return self.last if self.last and self.last["id"] > after else None

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path == "/api/agent/actions":
            self.last = {"id": self.last_id() + 1, "kind": body["kind"], "status": "running"}
            return dict(self.last)
        if path.startswith("/api/agent/actions/"):
            self.last["status"] = "done"
            return dict(self.last)
        return {"stopped": None}


class FakePage:
    """A page with some buttons; a click on an enabled one starts an action."""

    def __init__(self, hiui, buttons, text=""):
        self.hiui, self.buttons, self.text, self.clicks = hiui, buttons, text, []

    def eval(self, js):
        if js.startswith("document.body.innerText.includes("):
            return json.loads(js[len("document.body.innerText.includes("):-1]) in self.text
        want = json.loads(js.rsplit("(", 1)[1][:-1])
        b = self.buttons.get(want)
        return None if b is None else {"x": b[0], "y": b[1], "disabled": False, "inView": True}

    def click(self, x, y, button="left", count=1):
        self.clicks.append((x, y))
        n = self.hiui.last_id() + 1
        self.hiui.last = {"id": n, "kind": "ee", "status": "done"}
        self.text += f" #{n} done"

    def screenshot(self):
        return b"png"


@pytest.fixture
def fast(monkeypatch):
    DRIVER["run_fake"].__globals__.update(ENABLE_WAIT=0.05, EXPECT_WAIT=0.05)


def test_fake_script_clicks_and_checks(tmp_path, fast):
    hiui = FakeHiui()
    page = FakePage(hiui, {"Up 5 cm": (900, 300)}, text="agent (a person can take over)")
    steps = DRIVER["Steps"](tmp_path, page.screenshot)
    script = [{"expect": "agent (a person"}, {"click": "Up 5 cm"}, {"expect": "#1 done"}]
    assert DRIVER["run_fake"](page, hiui, script, steps) == 0
    assert page.clicks == [(900, 300)]
    lines = [json.loads(s) for s in (tmp_path / "steps.jsonl").read_text().splitlines()]
    assert [x["ok"] for x in lines] == [True, True, True]
    assert lines[1]["action"]["id"] == 1 and lines[1]["at"] == [900, 300]
    assert sorted(p.name for p in tmp_path.glob("*.png")) == ["000.png", "001.png", "002.png",
                                                              "003.png"]


def test_fake_script_fails_on_a_missing_button_or_text(tmp_path, fast):
    hiui = FakeHiui()
    page = FakePage(hiui, {})
    steps = DRIVER["Steps"](tmp_path, page.screenshot)
    assert DRIVER["run_fake"](page, hiui, [{"click": "Up 5 cm"}], steps) == 1
    assert DRIVER["run_fake"](page, hiui, [{"expect": "never"}], steps) == 1
    assert page.clicks == []


def test_api_tool_waits_for_the_action(monkeypatch):
    monkeypatch.setitem(DRIVER["api_tool"].__globals__, "time",
                        type("T", (), {"sleep": staticmethod(lambda s: None),
                                       "monotonic": staticmethod(lambda: 0.0)}))
    hiui = FakeHiui()
    r = DRIVER["api_tool"](hiui, "agent_action", {"kind": "hold"})
    assert r["status"] == "done"
    assert hiui.calls[0] == ("POST", "/api/agent/actions", {"kind": "hold", "args": {}})
    assert DRIVER["api_tool"](hiui, "nope", {})["http_error"] == 400


@pytest.mark.parametrize("model,key", [("openai", "OPENAI_API_KEY"),
                                       ("anthropic", "ANTHROPIC_API_KEY")])
def test_a_model_without_its_key_says_so(model, key, monkeypatch):
    monkeypatch.delenv(key, raising=False)
    with pytest.raises(SystemExit, match=key):
        DRIVER["main"](["--model", model, "--task", "x", "--url", "http://127.0.0.1:9"])


def test_ask_person_is_no_unless_y(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda q: "")
    assert DRIVER["ask_person"]("ok?") is False
    monkeypatch.setattr("builtins.input", lambda q: " Y ")
    assert DRIVER["ask_person"]("ok?") is True

    def eof(q):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert DRIVER["ask_person"]("ok?") is False
