"""The cloud computer plugin, app side: its tools and its live-view routes.
The manager and computer themselves are tested by running them (see README)."""

import asyncio

import httpx
import pytest

from app.config import settings
from app.plugins import computer


@pytest.fixture
def fake_manager(monkeypatch):
    """Stands in for the computer manager; records each request."""
    calls = []

    def handler(request: httpx.Request):
        calls.append(request)
        if request.url.path.endswith("/shell"):
            return httpx.Response(200, json={"exit_code": 0, "output": "hello\n"})
        if request.url.path.endswith("/browser/click"):
            return httpx.Response(200, json={"ok": False, "text": "Error: [9] isn't on the page any more."})
        if request.url.path.endswith(("/browser/mouse", "/browser/keys", "/browser/screenshot")):
            return httpx.Response(200, json={"ok": True, "text": "URL: https://example.com/\nlong page text", "image": "AAA"})
        return httpx.Response(200, json={"ok": True, "text": "URL: https://example.com/"})

    real = httpx.AsyncClient
    monkeypatch.setattr(computer.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    monkeypatch.setattr(settings, "manager_token", "secret")
    return calls


USER = {"id": 7}


def test_tools_reach_this_users_computer_with_the_token(fake_manager):
    text = asyncio.run(computer.browser_open(USER, "example.com"))
    assert text.startswith("URL: https://example.com/")
    request = fake_manager[0]
    assert str(request.url) == "http://manager/computers/7/browser/open"
    assert request.headers["X-Manager-Token"] == "secret"


def test_browser_errors_go_back_to_the_model(fake_manager):
    with pytest.raises(RuntimeError, match="isn't on the page any more"):
        asyncio.run(computer.browser_click(USER, 9))


def test_run_command_reports_exit_code(fake_manager):
    assert asyncio.run(computer.run_command(USER, "echo hello")) == "Exit code: 0\nhello\n"


def test_live_view_needs_a_computer_on_this_server(client, alice, monkeypatch):
    monkeypatch.setattr(settings, "computer_manager_url", "")
    assert client.get("/api/computer/view").status_code == 403
    assert client.post("/api/computer/input", json={"kind": "key", "key": "Enter"}).status_code == 403


def test_the_cloud_computer_is_built_in_when_the_server_runs_one(client, alice, monkeypatch):
    from app.plugins.registry import tools_for

    monkeypatch.setattr(settings, "computer_manager_url", "")
    assert "browser_open" not in tools_for(alice) and not client.get("/api/me").json()["computer"]
    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    assert "browser_open" in tools_for(alice) and client.get("/api/me").json()["computer"]
    # Not on the Plugins page, and it can't be switched off.
    assert "computer" not in {p["id"] for p in client.get("/api/plugins").json()["plugins"]}
    assert client.put("/api/plugins/computer", json={"enabled": False}).status_code == 404
    assert "browser_open" in tools_for(alice)


def test_a_mouse_click_needs_a_fresh_look_then_returns_a_screenshot(fake_manager):
    import json
    computer._last_look.pop(USER["id"], None)
    held = asyncio.run(computer.look_first(USER, {"x": 500, "y": 500}))
    assert "Nothing was clicked yet" in held.text and held.images == ["AAA"]
    assert asyncio.run(computer.look_first(USER, {"x": 500, "y": 500})) is None  # just looked
    seen = asyncio.run(computer.browser_click_at(USER, "[480, 520]", 300))
    request = fake_manager[-1]
    assert request.url.path == "/computers/7/browser/mouse"
    assert json.loads(request.content) == {"x": 500, "y": 300, "double": False}
    assert seen.images == ["AAA"] and "long page text" not in seen.text
