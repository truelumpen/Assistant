"""The bridge program (bridge/assistant-bridge.py), with the system commands faked."""

import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("bridge", Path(__file__).parents[1] / "bridge" / "assistant-bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)

# Two screens side by side; the second (focused) one starts at x=1920.
OUTPUTS = [
    {"name": "eDP-1", "active": True, "focused": False, "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}},
    {"name": "HDMI-A-1", "active": True, "focused": True, "rect": {"x": 1920, "y": 0, "width": 2560, "height": 1440}},
]


@pytest.fixture
def sway(monkeypatch):
    """A Sway screen whose commands are recorded instead of run."""
    calls = []

    def fake_run(args, data=None):
        calls.append((args, data))
        if args[:3] == ["swaymsg", "-t", "get_outputs"]:
            return json.dumps(OUTPUTS).encode()
        return b"JPEG"

    monkeypatch.setattr(bridge, "run", fake_run)
    monkeypatch.setattr(bridge.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(bridge.time, "sleep", lambda s: None)
    return bridge.Sway(), Commands(calls), calls


class Commands:
    """The commands run so far, skipping sway's read-only queries."""

    def __init__(self, calls):
        self.calls = calls

    def all(self):
        return [args for args, _ in self.calls if args[:2] != ["swaymsg", "-t"]]

    def __contains__(self, command):
        return command in self.all()

    def __getitem__(self, i):
        return self.all()[i]

    def count(self, command):
        return self.all().count(command)

    def clear(self):
        self.calls.clear()


def test_screenshot_is_of_the_focused_screen_scaled_down(sway):
    screen, commands, _ = sway
    assert screen.screenshot() == b"JPEG"
    assert commands[-1] == ["grim", "-o", "HDMI-A-1", "-s", "0.500", "-t", "jpeg", "-q", "75", "-"]


def test_click_maps_0_to_1000_onto_the_focused_screen(sway):
    screen, commands, _ = sway
    screen.click(500, 250, "left", False)
    assert ["swaymsg", "seat - cursor set 3200 360"] in commands  # 1920 + 2560/2, 1440/4
    assert ["swaymsg", "seat - cursor press button1"] in commands


def test_right_and_double_clicks(sway):
    screen, commands, _ = sway
    screen.click(0, 0, "right", False)
    assert ["swaymsg", "seat - cursor press button3"] in commands
    commands.clear()
    screen.click(0, 0, "left", True)
    assert commands.count(["swaymsg", "seat - cursor press button1"]) == 2


def test_shortcuts_hold_modifiers_around_the_key(sway):
    screen, commands, _ = sway
    screen.key("ctrl+shift+t")
    assert commands[-1] == ["wtype", "-M", "ctrl", "-M", "shift", "-k", "t", "-m", "shift", "-m", "ctrl"]
    screen.key("Enter")
    assert commands[-1] == ["wtype", "-k", "Return"]


def test_typed_text_goes_through_stdin(sway):
    screen, _, calls = sway
    screen.type("-rf --help")  # would look like options on the command line
    assert calls[-1] == (["wtype", "-"], b"-rf --help")


def test_unknown_modifier_is_a_clear_error():
    with pytest.raises(bridge.ScreenError, match="Unknown modifier"):
        bridge.split_keys("hyper+x")


def test_missing_tool_tells_the_user_what_to_install(monkeypatch):
    monkeypatch.setattr(bridge.shutil, "which", lambda name: None)
    with pytest.raises(bridge.ScreenError, match="'grim' isn't installed"):
        bridge.Sway()


def test_no_screen_flag_refuses_screen_jobs():
    result = bridge.handle({"type": "screen", "action": "screenshot"}, ask=False, allow_screen=False)
    assert "--no-screen" in result["error"]


def test_reading_a_missing_file_reports_the_error(tmp_path):
    result = bridge.handle({"type": "read", "path": str(tmp_path / "nope.txt")}, ask=False, allow_screen=True)
    assert "No such file" in result["error"]


def test_a_bad_job_never_stops_the_bridge():
    result = bridge.handle({"type": "list", "path": None, "x": object()}, ask=False, allow_screen=True)
    assert "error" in result or "output" in result
    result = bridge.handle({"type": "screen", "action": "click"}, ask=False, allow_screen=True)  # no x, y
    assert "error" in result


# ---------- Commands: stopping all of it, and output that can't fill the memory ----------


class MacCommands:
    def __init__(self, monkeypatch):
        self.run = []
        monkeypatch.setattr(bridge, "need", lambda program, hint: None)
        monkeypatch.setattr(bridge.Mac, "pointer", lambda self, x, y: "20,30")
        monkeypatch.setattr(bridge, "run", lambda args, data=None: self.run.append(args))


def test_scrolling_on_a_mac_never_clicks(monkeypatch):
    """Scrolling runs without approval, so it must not be a click on whatever is under the pointer."""
    mac = MacCommands(monkeypatch)
    bridge.Mac().scroll(10, 20, "down")
    bridge.Mac().scroll(10, 20, "up")
    assert mac.run == [["cliclick", "m:20,30", "kp:page-down"], ["cliclick", "m:20,30", "kp:page-up"]]
    assert not [part for args in mac.run for part in args if part.startswith(("c:", "dc:", "rc:", "tc:"))]
    bridge.Mac().click(10, 20, "left", False)  # a real click still clicks
    assert mac.run[-1] == ["cliclick", "c:20,30"]


def shell_job(command: str) -> dict:
    return {"id": "j1", "type": "shell", "command": command}


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(bridge, "CHECK_EVERY", 0.05)


def survived(marker: Path, wait: float = 0.6) -> bool:
    bridge.time.sleep(wait)
    return marker.exists()


def test_a_timed_out_command_takes_what_it_started_with_it(tmp_path, monkeypatch, quick):
    monkeypatch.setattr(bridge, "SHELL_SECONDS", 0.1)
    marker = tmp_path / "child-survived.txt"
    # A child in the background that would write a file after the bridge says "stopped".
    result = bridge.run_shell(shell_job(f"(sleep 0.4; echo survived > '{marker}') & wait"), False)
    assert "stopped after" in result["error"]
    assert not survived(marker)


def test_a_command_is_stopped_when_the_reply_that_asked_for_it_is(tmp_path, quick):
    marker = tmp_path / "child-survived.txt"
    asked = []

    def wanted():
        asked.append(1)
        return len(asked) < 2  # the user pressed Stop in the chat

    result = bridge.run_shell(shell_job(f"(sleep 0.5; echo survived > '{marker}') & wait"), False, wanted)
    assert "reply was stopped" in result["error"]
    assert not survived(marker)


def test_ctrl_c_stops_the_running_command_too(tmp_path, monkeypatch, quick):
    marker = tmp_path / "child-survived.txt"

    def ctrl_c():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        bridge.run_shell(shell_job(f"(sleep 0.4; echo survived > '{marker}') & wait"), False, ctrl_c)
    assert not survived(marker)


def test_a_finished_command_returns_its_output_and_exit_code(quick):
    assert bridge.run_shell(shell_job("echo hello; exit 3"), False) == {"output": "hello\n", "exit_code": 3}


def test_a_flood_of_output_is_cut_as_it_arrives(quick, monkeypatch):
    kept = []
    real_add = bridge.Clip.add

    def add(self, data):
        real_add(self, data)
        kept.append(len(self.head) + len(self.tail))

    monkeypatch.setattr(bridge.Clip, "add", add)
    # 5 MB: far more than is kept, far less than would trouble the machine running the tests.
    result = bridge.run_shell(shell_job("echo START; head -c 5000000 /dev/zero | tr '\\0' x; echo; echo END"), False)
    assert result["exit_code"] == 0
    assert max(kept) <= bridge.OUTPUT_CHARS  # never more than this in memory, at any point
    assert result["output"].startswith("START\n") and result["output"].endswith("END\n")
    assert "bytes of output cut" in result["output"] and len(result["output"]) < bridge.OUTPUT_CHARS + 100


def test_asking_whether_a_job_is_still_wanted(monkeypatch):
    import urllib.error

    answers = iter([{"wanted": True}, {"wanted": False},
                    urllib.error.HTTPError("u", 401, "gone", {}, None), urllib.error.URLError("offline")])

    def request(method, path, body=None, token=None, timeout=40):
        assert (method, path, token) == ("GET", "/api/bridge/jobs/j1", "t")
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(bridge, "request", request)
    job = {"id": "j1"}
    # Wanted; stopped in the chat; this computer disconnected; server unreachable (the time limit still applies).
    assert [bridge.still_wanted(job, "t") for _ in range(4)] == [True, False, False, True]
