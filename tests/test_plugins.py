import asyncio
import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import tools_for
from mcp import Client
from mcp.server.mcpserver import MCPServer

from app.config import settings
from app.db import get_db
from app.plugins import connectors, oauth, store, telegram
from app.plugins.registry import PLUGINS


@pytest.fixture
def github_configured(monkeypatch):
    monkeypatch.setattr(settings, "github_client_id", "client-123")
    monkeypatch.setattr(settings, "github_client_secret", "secret-456")


def read_events(resp) -> list[dict]:
    return [json.loads(line[6:]) for line in resp.text.split("\n\n") if line.startswith("data: ")]


def by_id(client) -> dict:
    return {p["id"]: p for p in client.get("/api/plugins").json()["plugins"]}


def test_core_plugins_are_on_and_account_plugins_off(client, alice, github_configured):
    plugins = by_id(client)
    assert "web" not in plugins  # built in: always on, not on the page
    assert plugins["memory"]["enabled"]
    assert not plugins["github"]["enabled"]
    assert plugins["github"]["status"] == "needs_connect"
    assert plugins["notion"]["status"] == "unavailable"  # no Notion app set up in tests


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


def test_switching_on_an_unconnected_plugin_asks_to_connect(client, alice, github_configured):
    resp = client.put("/api/plugins/github", json={"enabled": True}).json()
    assert resp == {"connect_url": "/plugins/github/connect"}
    assert client.put("/api/plugins/notion", json={"enabled": True}).status_code == 403  # not set up


def test_oauth_connect_and_callback(client, alice, github_configured, monkeypatch):
    resp = client.get("/plugins/github/connect", follow_redirects=False)
    consent = urlsplit(resp.headers["location"])
    params = parse_qs(consent.query)
    assert consent.netloc == "github.com"
    assert params["client_id"] == ["client-123"]
    assert params["scope"] == ["repo"]

    async def fake_exchange(provider, data):
        assert data["code"] == "the-code"
        return {"access_token": "gho_secret"}

    monkeypatch.setattr(oauth, "exchange", fake_exchange)

    # A forged state is turned away.
    bad = client.get("/plugins/callback/github?state=forged&code=the-code", follow_redirects=False)
    assert bad.headers["location"] == "/?plugin_error=1"

    # The session was used up by the forged attempt, so start again for the real one.
    resp = client.get("/plugins/github/connect", follow_redirects=False)
    state = parse_qs(urlsplit(resp.headers["location"]).query)["state"][0]
    ok = client.get(f"/plugins/callback/github?state={state}&code=the-code", follow_redirects=False)
    assert ok.headers["location"] == "/?plugin_connected=github"

    github = by_id(client)["github"]
    assert github["enabled"] and github["status"] == "ready"
    assert "github_repos" in tools_for(alice)

    # Tokens are encrypted at rest.
    with get_db() as db:
        raw = db.execute("SELECT credentials FROM user_plugins WHERE plugin_id = 'github'").fetchone()[0]
    assert "gho_secret" not in raw

    # Disconnecting removes them.
    client.delete("/api/plugins/github/connection")
    assert store.credentials(alice["id"], "github") is None
    assert by_id(client)["github"]["status"] == "needs_connect"


def test_an_expiring_token_is_refreshed(client, alice, monkeypatch):
    store.save_credentials(alice["id"], "github", {
        "access_token": "old", "refresh_token": "ghr_refresh", "expires_at": time.time() - 10,
    })

    async def fake_exchange(provider, data):
        assert data == {"grant_type": "refresh_token", "refresh_token": "ghr_refresh"}
        return {"access_token": "new", "expires_at": time.time() + 3600}

    monkeypatch.setattr(oauth, "exchange", fake_exchange)
    assert asyncio.run(oauth.access_token(alice["id"], "github", "github")) == "new"
    # The refresh token is kept even though the refresh didn't return a new one.
    assert store.credentials(alice["id"], "github")["refresh_token"] == "ghr_refresh"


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
        return "93.184.216.34"

    monkeypatch.setattr(connectors, "public_address", public)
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


# ---------- Connectors connect only to the address that was checked ----------


class Network:
    """A fake network under the connector's transport: what DNS answers, and every
    connection that was really attempted (address, Host header, TLS name)."""

    def __init__(self, monkeypatch, answers: list):
        import httpx2

        self.answers, self.lookups, self.connections = answers, [], []

        async def lookup(host):
            self.lookups.append(host)
            return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

        def server(request: httpx2.Request) -> httpx2.Response:
            self.connections.append((request.url.host, request.headers["host"], request.extensions.get("sni_hostname")))
            if request.url.path == "/old":
                return httpx2.Response(307, headers={"location": "/mcp"})
            return httpx2.Response(200, json={"ok": True})

        monkeypatch.setattr(connectors, "public_address", lookup)
        self.transport = connectors.PublicOnly(inner=httpx2.MockTransport(server))
        # The connector's own client, as open_client builds it, on this network.
        monkeypatch.setattr(connectors.httpx2, "AsyncHTTPTransport", lambda: httpx2.MockTransport(server))


def test_a_connector_request_goes_to_the_checked_address_under_the_servers_name(monkeypatch):
    import httpx2

    net = Network(monkeypatch, ["93.184.216.34"])

    async def go():
        async with httpx2.AsyncClient(transport=net.transport, follow_redirects=True) as http:
            return await http.post("https://mcp.example/old", json={})

    assert asyncio.run(go()).status_code == 200
    # Both hops (the redirect too) were looked up, and each went to the address just checked,
    # with the server's own name for Host and for the certificate.
    assert net.lookups == ["mcp.example", "mcp.example"]
    assert net.connections == [("93.184.216.34", "mcp.example", "mcp.example")] * 2


def test_a_name_that_moves_to_a_private_address_is_not_connected_to(monkeypatch):
    """DNS rebinding: public when checked, this server's own network on the next lookup."""
    import httpx2

    net = Network(monkeypatch, ["93.184.216.34", None])  # None: not (only) public any more

    async def go():
        async with httpx2.AsyncClient(transport=net.transport) as http:
            first = await http.post("https://mcp.example/mcp", json={})
            with pytest.raises(httpx2.ConnectError, match="not on the public internet"):
                await http.post("https://mcp.example/mcp", json={})  # the reconnect
            return first

    assert asyncio.run(go()).status_code == 200
    assert net.connections == [("93.184.216.34", "mcp.example", "mcp.example")]  # the second never left


def test_plain_http_is_refused_by_the_transport(monkeypatch):
    import httpx2

    net = Network(monkeypatch, ["93.184.216.34"])

    async def go():
        async with httpx2.AsyncClient(transport=net.transport) as http:
            await http.get("http://mcp.example/mcp")

    with pytest.raises(httpx2.ConnectError, match="https"):
        asyncio.run(go())
    assert net.connections == []


def test_a_connector_tool_call_uses_that_transport(monkeypatch):
    """The real path: the tool the model calls, through the MCP client, down to the network."""
    net = Network(monkeypatch, [None])
    tool = connectors._as_tool("Demo", "https://moved.example/mcp", None,
                               {"name": "shout", "description": "", "input_schema": None})
    with pytest.raises(Exception):  # noqa: B017  whatever the MCP client makes of a refused connection
        asyncio.run(tool.run({}))
    assert net.lookups and net.connections == []  # asked DNS, then connected nowhere

    net.answers[:] = ["93.184.216.34"]
    with pytest.raises(Exception):  # noqa: B017  the fake server is no MCP server; reaching it is the point
        asyncio.run(tool.run({}))
    assert net.connections and all(c == ("93.184.216.34", "moved.example", "moved.example") for c in net.connections)
