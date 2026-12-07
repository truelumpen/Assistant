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


def test_live_view_needs_the_plugin_switched_on(client, alice, monkeypatch):
    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    client.put("/api/plugins/computer", json={"enabled": False})
    assert client.get("/api/computer/view").status_code == 403
    assert client.post("/api/computer/input", json={"kind": "key", "key": "Enter"}).status_code == 403


def test_computer_plugin_is_on_by_default_and_hidden_without_a_manager(client, alice, monkeypatch):
    monkeypatch.setattr(settings, "computer_manager_url", "")
    plugins = {p["id"]: p for p in client.get("/api/plugins").json()["plugins"]}
    assert plugins["computer"]["status"] == "unavailable"
    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    plugins = {p["id"]: p for p in client.get("/api/plugins").json()["plugins"]}
    assert plugins["computer"]["status"] == "ready" and plugins["computer"]["enabled"]
