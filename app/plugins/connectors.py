"""Custom connectors: any MCP server, added by URL, becomes a set of tools.

MCP (Model Context Protocol) is the common plugin format for AI assistants.
When a user adds a server we ask it which tools it offers and save that list;
each tool then shows up for the model like a built-in one. These tools come
from someone else's server, so every call needs the user's approval, whatever
the Settings say.
"""

import json
import re
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from app.db import get_db
from app.plugins import store
from app.tools.base import Tool
from app.tools.web import public_address

MAX_TOOLS = 30  # a server offering hundreds of tools would crowd out the model's context
RESULT_CHARS = 8_000


class PublicOnly(httpx2.AsyncBaseTransport):
    """Sends each request to an address that was looked up and checked for that
    very request, and to no other.

    Checking the name first and then letting the HTTP client look it up again
    leaves a gap: the name can answer with a public address for the check and
    with 127.0.0.1 a moment later (DNS rebinding). Here there is one lookup; the
    request goes to that address, while the Host header and the TLS name stay the
    server's own, so its certificate is still verified against its name.
    Being the transport, this sees everything the MCP client sends: the first
    call, reconnects, and any redirect it follows."""

    def __init__(self, inner: httpx2.AsyncBaseTransport | None = None):
        self._inner = inner or httpx2.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        host = request.url.host
        if request.url.scheme != "https":
            raise httpx2.ConnectError("Connectors are only reached over https.", request=request)
        address = await public_address(host)
        if address is None:
            raise httpx2.ConnectError("That address is not on the public internet.", request=request)
        # A copy goes out: the caller's request keeps its name, which is what a
        # redirect is resolved against and compared with.
        pinned = httpx2.Request(
            request.method, request.url.copy_with(host=address),
            headers=request.headers,  # Host was set from the name, and stays
            stream=request.stream, extensions={**request.extensions, "sni_hostname": host},
        )
        return await self._inner.handle_async_request(pinned)

    async def aclose(self) -> None:
        await self._inner.aclose()


@asynccontextmanager
async def open_client(url: str, token: str | None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx2.AsyncClient(headers=headers, timeout=30, transport=PublicOnly()) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            yield client


async def check_url(url: str) -> None:
    """A clear answer when a connector is added. What holds the line on every
    request afterwards is the transport above."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("The connector URL must start with https://")
    if await public_address(parts.hostname) is None:
        raise ValueError("That address is not on the public internet.")


async def discover(url: str, token: str | None) -> list[dict]:
    """Connects once and returns the server's tools as plain dicts."""
    await check_url(url)
    async with open_client(url, token) as client:
        listed = await client.list_tools()
    return [
        {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
        for t in listed.tools[:MAX_TOOLS]
    ]


async def add(user_id: int, name: str, url: str, token: str | None) -> dict:
    tools = await discover(url, token)
    with get_db() as db:
        connector_id = db.execute(
            "INSERT INTO connectors (user_id, name, url, credentials, tools) VALUES (?, ?, ?, ?, ?) RETURNING id",
            (user_id, name, url, store.encrypt({"token": token}) if token else None, json.dumps(tools)),
        ).fetchone()["id"]
    return {"id": connector_id, "name": name, "url": url, "enabled": True, "tools": [t["name"] for t in tools]}


def list_for(user_id: int) -> list[dict]:
    with get_db() as db:
        rows = db.execute(
            "SELECT id, name, url, enabled, tools FROM connectors WHERE user_id = ? ORDER BY id", (user_id,)
        ).fetchall()
    return [
        {"id": r["id"], "name": r["name"], "url": r["url"], "enabled": bool(r["enabled"]),
         "tools": [t["name"] for t in json.loads(r["tools"])]}
        for r in rows
    ]


def set_enabled(user_id: int, connector_id: int, enabled: bool) -> bool:
    with get_db() as db:
        return db.execute(
            "UPDATE connectors SET enabled = ? WHERE id = ? AND user_id = ?", (enabled, connector_id, user_id)
        ).rowcount > 0


def remove(user_id: int, connector_id: int) -> bool:
    with get_db() as db:
        return db.execute(
            "DELETE FROM connectors WHERE id = ? AND user_id = ?", (connector_id, user_id)
        ).rowcount > 0


def tool_name(connector_name: str, tool: str) -> str:
    """e.g. ("Linear", "create_issue") -> "linear_create_issue": unique, and safe for the model."""
    prefix = re.sub(r"[^a-z0-9]+", "_", connector_name.lower()).strip("_")[:20] or "mcp"
    return re.sub(r"[^a-zA-Z0-9_-]", "_", f"{prefix}_{tool}")[:64]


def tools_for(user_id: int) -> list[Tool]:
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM connectors WHERE user_id = ? AND enabled = 1", (user_id,)
        ).fetchall()
    tools = []
    for row in rows:
        token = store.decrypt(row["credentials"])["token"] if row["credentials"] else None
        for spec in json.loads(row["tools"]):
            tools.append(_as_tool(row["name"], row["url"], token, spec))
    return tools


def _as_tool(connector: str, url: str, token: str | None, spec: dict) -> Tool:
    async def run(user: dict, **args) -> str:
        # open_client connects only to public addresses, checked per request (PublicOnly).
        async with open_client(url, token) as client:
            result = await client.call_tool(spec["name"], args)
        text = "\n".join(getattr(part, "text", f"[{type(part).__name__}]") for part in result.content)
        if result.is_error:
            raise RuntimeError(text or "the connector reported an error")
        return text[:RESULT_CHARS] or "(no output)"

    return Tool(
        name=tool_name(connector, spec["name"]),
        description=f"[{connector}] {spec['description']}",
        parameters=spec["input_schema"] or {"type": "object", "properties": {}},
        run=run,
        label=lambda args: f"Using {connector}: {spec['name']}",
        risky=True,
        always_ask=True,  # a third-party server's tool: asked whatever the Settings say
    )
