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
