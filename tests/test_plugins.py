import asyncio
import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer

from app.config import settings
from app.db import get_db
from app.plugins import connectors, oauth, store, telegram
from app.plugins.registry import PLUGINS, tools_for


@pytest.fixture
def google_configured(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "client-123")
    monkeypatch.setattr(settings, "google_client_secret", "secret-456")
    monkeypatch.setattr(settings, "google_published", True)


def test_google_plugins_stay_hidden_until_the_app_is_published(client, alice, google_configured, monkeypatch):
    monkeypatch.setattr(settings, "google_published", False)
    assert "gmail" not in by_id(client)
    assert client.put("/api/plugins/gmail", json={"enabled": True}).status_code == 403
    assert client.get("/plugins/gmail/connect", follow_redirects=False).headers["location"].startswith("/?plugin_error")


def read_events(resp) -> list[dict]:
    return [json.loads(line[6:]) for line in resp.text.split("\n\n") if line.startswith("data: ")]


def by_id(client) -> dict:
    return {p["id"]: p for p in client.get("/api/plugins").json()["plugins"]}


def test_core_plugins_are_on_and_account_plugins_off(client, alice, google_configured):
    plugins = by_id(client)
    assert "web" not in plugins  # built in: always on, not on the page
    assert plugins["memory"]["enabled"]
    assert not plugins["google_calendar"]["enabled"]
    assert plugins["google_calendar"]["status"] == "needs_connect"
    assert plugins["github"]["status"] == "unavailable"  # no GitHub app set up in tests
    assert plugins["gmail"]["status"] == "needs_connect"


def test_a_switched_off_plugins_tool_says_so_instead_of_running(client, alice, fake_model, monkeypatch):
    from app.tools import memory

    async def must_not_run(*args, **kwargs):
        raise AssertionError("the real search ran")

    monkeypatch.setattr(memory, "remember", must_not_run)
    client.put("/api/plugins/memory", json={"enabled": False})
    fake_model.rounds = [[{"name": "remember", "arguments": {"fact": "Likes tea"}}], ["Switch on Memory."]]
    chat = client.post("/api/chats").json()
    events = read_events(client.post(f"/api/chats/{chat['id']}/messages", json={"content": "I like tea"}))

    # The model still sees the tool, so it picks the right one; the call only reports that it's off.
    assert "remember" in fake_model.tool_names[0]
    assert {"type": "tool_start", "label": "Memory is off", "computer": False} in events
    result = fake_model.seen[1][-1]
    assert result["role"] == "tool" and "Memory plugin is off" in result["content"]
    assert client.get("/api/memories").json() == []


def test_switching_on_an_unconnected_plugin_asks_to_connect(client, alice, google_configured):
    resp = client.put("/api/plugins/google_calendar", json={"enabled": True}).json()
    assert resp == {"connect_url": "/plugins/google_calendar/connect"}
    assert client.put("/api/plugins/github", json={"enabled": True}).status_code == 403  # not set up


def test_oauth_connect_and_callback(client, alice, google_configured, monkeypatch):
    resp = client.get("/plugins/google_calendar/connect", follow_redirects=False)
    consent = urlsplit(resp.headers["location"])
    params = parse_qs(consent.query)
    assert consent.netloc == "accounts.google.com"
    assert params["client_id"] == ["client-123"]
    assert "calendar.events" in params["scope"][0]
    assert params["access_type"] == ["offline"]

    async def fake_exchange(provider, data):
        assert data["code"] == "the-code"
        return {"access_token": "ya29.secret", "refresh_token": "1//refresh", "expires_at": time.time() + 3600}

    monkeypatch.setattr(oauth, "exchange", fake_exchange)

    # A forged state is turned away.
    bad = client.get("/plugins/callback/google?state=forged&code=the-code", follow_redirects=False)
    assert bad.headers["location"] == "/?plugin_error=1"

    # The session was used up by the forged attempt, so start again for the real one.
    resp = client.get("/plugins/google_calendar/connect", follow_redirects=False)
    state = parse_qs(urlsplit(resp.headers["location"]).query)["state"][0]
    ok = client.get(f"/plugins/callback/google?state={state}&code=the-code", follow_redirects=False)
    assert ok.headers["location"] == "/?plugin_connected=google_calendar"

    calendar = by_id(client)["google_calendar"]
    assert calendar["enabled"] and calendar["status"] == "ready"
    assert "calendar_events" in tools_for(alice)

    # Tokens are encrypted at rest.
    with get_db() as db:
        raw = db.execute("SELECT credentials FROM user_plugins WHERE plugin_id = 'google_calendar'").fetchone()[0]
    assert "ya29" not in raw

    # Disconnecting removes them.
    client.delete("/api/plugins/google_calendar/connection")
    assert store.credentials(alice["id"], "google_calendar") is None
    assert by_id(client)["google_calendar"]["status"] == "needs_connect"


def test_expired_google_token_is_refreshed(client, alice, monkeypatch):
    store.save_credentials(alice["id"], "gmail", {
        "access_token": "old", "refresh_token": "1//refresh", "expires_at": time.time() - 10,
    })

    async def fake_exchange(provider, data):
        assert data == {"grant_type": "refresh_token", "refresh_token": "1//refresh"}
        return {"access_token": "new", "expires_at": time.time() + 3600}

    monkeypatch.setattr(oauth, "exchange", fake_exchange)
    assert asyncio.run(oauth.access_token(alice["id"], "gmail", "google")) == "new"
    # The refresh token is kept even though the refresh didn't return a new one.
    assert store.credentials(alice["id"], "gmail")["refresh_token"] == "1//refresh"


def test_telegram_link_code_connects_the_chat(client, alice, monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_username", "assistant_bot")
    sent = []

    async def fake_send(chat_id, text):
        sent.append((chat_id, text))

    monkeypatch.setattr(telegram, "send", fake_send)
    code = telegram.link_url(alice["id"]).split("start=")[1]

    asyncio.run(telegram.handle_update({"message": {"text": f"/start {code}", "chat": {"id": 777}}}))

    assert store.credentials(alice["id"], "telegram") == {"chat_id": 777}
    assert "Connected" in sent[0][1]
    # A code works once.
    asyncio.run(telegram.handle_update({"message": {"text": f"/start {code}", "chat": {"id": 999}}}))
    assert "expired" in sent[1][1]


# ---------- Custom connectors ----------


def demo_server() -> MCPServer:
    server = MCPServer("demo")

    @server.tool()
    def shout(text: str) -> str:
        """Repeat text in capitals"""
        return text.upper()

    return server


@pytest.fixture
def mcp_server(monkeypatch):
    """Points connectors at an in-process MCP server instead of the network."""
    server = demo_server()

    async def public(host):
        return True

    monkeypatch.setattr(connectors, "is_public", public)
    monkeypatch.setattr(connectors, "open_client", lambda url, token: Client(server))


def test_custom_connector_tools_reach_the_model_and_need_approval(client, alice, mcp_server):
    resp = client.post("/api/connectors", json={"name": "Demo Tools", "url": "https://mcp.example.com/mcp"})
    assert resp.json()["tools"] == ["shout"]

    tool = tools_for(alice)["demo_tools_shout"]
    assert tool.risky
    assert asyncio.run(tool.run(alice, text="hello")) == "HELLO"

    connector_id = resp.json()["id"]
    client.put(f"/api/connectors/{connector_id}", json={"enabled": False})
    assert "demo_tools_shout" not in tools_for(alice)
    client.delete(f"/api/connectors/{connector_id}")
    assert client.get("/api/plugins").json()["connectors"] == []


@pytest.mark.parametrize("url", ["http://mcp.example.com/mcp", "https://127.0.0.1/mcp", "https://192.168.1.5/mcp"])
def test_connector_urls_must_be_public_https(client, alice, url):
    resp = client.post("/api/connectors", json={"name": "Bad", "url": url})
    assert resp.status_code == 400


def test_connector_tool_names_are_safe():
    assert connectors.tool_name("Linear (work)", "create-issue") == "linear_work_create-issue"
    assert len(connectors.tool_name("x" * 50, "y" * 80)) == 64


def test_every_plugin_tool_has_a_unique_name():
    names = [t.name for p in PLUGINS.values() for t in p.tools]
    assert len(names) == len(set(names))
