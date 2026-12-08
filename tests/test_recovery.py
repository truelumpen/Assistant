"""Keeping a reply alive when something goes wrong, and cleaning up after it."""

import asyncio
import json
import os
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app import agent, approvals, chat, scheduler
from app.db import get_db
from app.plugins import device
from app.tools import memory
from app.tools.base import Tool
from app.uploads import save_file, upload_dir


def read_events(resp) -> list[dict]:
    return [json.loads(line[6:]) for line in resp.text.split("\n\n") if line.startswith("data: ")]


def said(events) -> str:
    return "".join(e["text"] for e in events if e["type"] == "token")


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(agent, "RETRY_WAIT", 0)


def test_a_dropped_connection_to_the_model_is_retried(client, alice, fake_model):
    fake_model.rounds = [[httpx.ConnectError("refused")], ["Back again"]]
    chat_id = client.post("/api/chats").json()["id"]
    events = read_events(client.post(f"/api/chats/{chat_id}/messages", json={"content": "Hi"}))
    assert said(events) == "Back again" and events[-1]["type"] == "done"
    assert fake_model.seen[1][-1]["content"] == "Hi"  # nothing was said, so nothing to explain


def test_a_reply_cut_off_midway_goes_on_from_there(client, alice, fake_model):
    from app.llm import ReplyCutOff

    fake_model.rounds = [["The capital is", ReplyCutOff("gone")], [" Paris."]]
    chat_id = client.post("/api/chats").json()["id"]
    client.post(f"/api/chats/{chat_id}/messages", json={"content": "Capital of France?"})
    assert fake_model.seen[1][-2] == {"role": "assistant", "content": "The capital is"}
    assert fake_model.seen[1][-1]["content"] == agent.CUT_OFF_NOTE


def test_a_model_that_stays_away_gives_the_error(client, alice, fake_model):
    fake_model.rounds = [[httpx.ConnectError("refused")]] * agent.ATTEMPTS
    chat_id = client.post("/api/chats").json()["id"]
    events = read_events(client.post(f"/api/chats/{chat_id}/messages", json={"content": "Hi"}))
    assert events[-1] == {"type": "error", "message": "The model is unreachable right now."}


def test_a_stream_without_an_end_counts_as_cut_off(monkeypatch):
    from app import llm

    def handler(request):
        return httpx.Response(200, text='{"message": {"content": "Half a"}}\n')

    real = httpx.AsyncClient
    monkeypatch.setattr(llm.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def read():
        return [item async for item in llm.stream_chat([], [])]

    with pytest.raises(llm.ReplyCutOff):
        asyncio.run(read())


def test_an_empty_reply_is_asked_again(client, alice, fake_model):
    fake_model.rounds = [[], ["Here you go"]]
    chat_id = client.post("/api/chats").json()["id"]
    events = read_events(client.post(f"/api/chats/{chat_id}/messages", json={"content": "Hi"}))
    assert said(events) == "Here you go"
    assert fake_model.seen[1][-1]["content"] == agent.EMPTY_NOTE


def test_replies_that_stay_empty_end_with_a_message_not_a_blank(client, alice, fake_model):
    fake_model.rounds = [[]] * (agent.NUDGES + 1)
    chat_id = client.post("/api/chats").json()["id"]
    events = read_events(client.post(f"/api/chats/{chat_id}/messages", json={"content": "Hi"}))
    assert said(events) == agent.NO_REPLY
    assert client.get(f"/api/chats/{chat_id}/messages").json()[-1]["content"] == agent.NO_REPLY


def slow_tool(monkeypatch, seconds: float):
    async def run(user):
        await asyncio.sleep(seconds)
        return "done"

    tool = Tool(name="slow", description="", parameters={"type": "object", "properties": {}}, run=run,
                label=lambda args: "Being slow")
    monkeypatch.setattr(agent.catalog, "groups_for", lambda user: {"test": [tool]})


def test_a_tool_that_hangs_is_stopped(client, alice, fake_model, monkeypatch):
    slow_tool(monkeypatch, 5)
    monkeypatch.setattr(agent, "TOOL_TIMEOUT", 0.05)
    fake_model.rounds = [[{"name": "slow", "arguments": {}}], ["It didn't answer."]]
    chat_id = client.post("/api/chats").json()["id"]
    events = read_events(client.post(f"/api/chats/{chat_id}/messages", json={"content": "Go"}))
    assert {"type": "tool_end", "status": "error"} in events
    assert fake_model.seen[1][-1]["content"].startswith("Error: no answer after")


def test_arguments_that_are_not_an_object_dont_break_the_reply(client, alice, fake_model, monkeypatch):
    slow_tool(monkeypatch, 0)
    fake_model.rounds = [[{"name": "slow", "arguments": "oops"}], ["Done."]]
    chat_id = client.post("/api/chats").json()["id"]
    events = read_events(client.post(f"/api/chats/{chat_id}/messages", json={"content": "Go"}))
    assert {"type": "tool_end", "status": "done"} in events and events[-1]["type"] == "done"


def test_the_saved_steps_survive_garbage_collection(client, alice, fake_model, monkeypatch):
    """A long chat is cut from the front while the reply runs; what the reply did
    must still be saved whole (it used to be found by a position that had moved)."""
    chat_id = client.post("/api/chats").json()["id"]
    fake_model.rounds = [["x" * 3000], ["y" * 3000]]
    for _ in range(2):
        client.post(f"/api/chats/{chat_id}/messages", json={"content": "z" * 3000})
    monkeypatch.setattr(agent.settings, "num_ctx", agent.REPLY_ROOM + 2500)
    fake_model.rounds = [[{"name": "remember", "arguments": {"fact": "Likes tea"}}], ["Noted."]]
    client.post(f"/api/chats/{chat_id}/messages", json={"content": "I like tea"})
    assert len(fake_model.seen[-1]) < 8  # the old exchanges did go
    with get_db() as db:
        trace = json.loads(db.execute("SELECT trace FROM messages ORDER BY id DESC LIMIT 1").fetchone()["trace"])
    assert [m["role"] for m in trace] == ["assistant", "tool", "assistant"]
    assert trace[0]["tool_calls"][0]["function"]["name"] == "remember"


def test_an_interrupted_call_is_replayed_with_a_result():
    turn = [
        {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "a"}}, {"function": {"name": "b"}}]},
        {"role": "tool", "tool_name": "a", "content": "ok"},
        {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "c"}}]},
    ]
    trace = chat.make_trace(turn)
    assert [(m["role"], m.get("tool_name")) for m in trace] == [
        ("assistant", None), ("tool", "a"), ("tool", "b"), ("assistant", None), ("tool", "c")]
    assert trace[2]["content"] == trace[4]["content"] == chat.INTERRUPTED


def test_a_message_too_long_for_the_window_is_cut_to_fit(monkeypatch):
    monkeypatch.setattr(agent.settings, "num_ctx", agent.REPLY_ROOM + 2000)
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "Summarise this.\n" + "word " * 20_000},
    ]
    estimate = agent.collect_garbage(messages, [])
    assert estimate <= 2000 and messages[1]["content"].startswith("Summarise this.")
    assert messages[1]["content"].endswith(agent.FIT_NOTE)
    assert messages[0]["content"] == "rules"


def test_an_unanswered_approval_is_forgotten_when_the_reply_is_dropped():
    async def run():
        async def act(user):
            return "done"

        tool = Tool(name="t", description="", parameters={}, run=act, label=lambda a: "T", risky=True)
        before = dict(approvals._pending)
        events = agent.run_tool({"id": 1, "full_access": 0}, tool, "t", {})
        async for event in events:
            if event["type"] == "approval":
                break
        assert len(approvals._pending) == len(before) + 1
        await events.aclose()  # the tab closed while the question was on screen
        assert approvals._pending == before

    asyncio.run(run())


def test_a_job_nobody_waits_for_is_not_handed_to_the_bridge(monkeypatch):
    async def run():
        monkeypatch.setattr(device, "POLL_WAIT", 0.05)
        link = device._links.setdefault(7, device.Link())
        await link.jobs.put({"id": "stale", "type": "shell", "command": "rm -rf ~"})
        link.results["live"] = asyncio.get_running_loop().create_future()
        await link.jobs.put({"id": "live", "type": "list"})
        assert (await device.next_job(7))["id"] == "live"
        assert await device.next_job(7) is None

    asyncio.run(run())
    device._links.pop(7, None)


def test_expired_codes_are_dropped():
    codes = {"old": (1, time.time() - 1), "fresh": (1, time.time() + 60)}
    new = device.new_code(codes, 2, 600, 9)
    assert set(codes) == {"fresh", new}


def test_memory_is_capped_in_total_size(client, alice, monkeypatch):
    monkeypatch.setattr(memory, "MAX_TOTAL_CHARS", 30)
    assert asyncio.run(memory.remember(alice, "Likes green tea")) == "Saved."
    assert asyncio.run(memory.remember(alice, "Works as a carpenter")).startswith("Memory is full")


def test_uploads_no_message_uses_are_swept(client, alice):
    used, unused, recent = (save_file(alice["id"], "a.txt", "document", "text/plain", b"x", "x") for _ in range(3))
    chat_id = client.post("/api/chats").json()["id"]
    with get_db() as db:
        db.execute("INSERT INTO messages (chat_id, role, content, attachments) VALUES (?, 'user', 'see', ?)",
                   (chat_id, json.dumps([used])))
        db.execute("UPDATE uploads SET created_at = '2020-01-01 00:00:00' WHERE id IN (?, ?)", (used, unused))
    (upload_dir() / "stray").write_bytes(b"x")
    os.utime(upload_dir() / "stray", (0, 0))

    assert scheduler.sweep_uploads() == 2
    assert sorted(os.listdir(upload_dir())) == sorted([used, recent])
    with get_db() as db:
        assert {r["id"] for r in db.execute("SELECT id FROM uploads")} == {used, recent}
    assert scheduler.sweep_uploads(datetime.now(UTC) + timedelta(days=2)) == 1  # the recent one, once it's old


def test_a_connector_cannot_replace_a_built_in_tool(client, alice, monkeypatch):
    from app.plugins import connectors, registry

    async def run(user):
        return ""

    fake = Tool(name="web_search", description="", parameters={}, run=run, label=lambda a: "", always_ask=True)
    other = Tool(name="web_lookup", description="", parameters={}, run=run, label=lambda a: "", always_ask=True)
    monkeypatch.setattr(connectors, "tools_for", lambda user_id: [fake, other])
    groups = registry.groups_for(alice)
    assert [t.name for t in groups["connectors"]] == ["web_lookup"]
    assert registry.tools_for(alice)["web_search"].always_ask is False


def test_a_connector_is_checked_again_on_every_call(monkeypatch):
    from app.plugins import connectors

    async def private(host):
        return False

    monkeypatch.setattr(connectors, "is_public", private)
    tool = connectors._as_tool("Demo", "https://moved.example/mcp", None,
                               {"name": "shout", "description": "", "input_schema": None})
    with pytest.raises(ValueError, match="not on the public internet"):
        asyncio.run(tool.run({}))


def test_nat64_addresses_are_not_public(monkeypatch):
    from app.tools import web

    async def lookup(host, port):
        return [(None, None, None, None, ("64:ff9b::7f00:1", 0, 0, 0))]

    async def run():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
        return await web.public_address("sneaky.example")

    assert asyncio.run(run()) is None


def test_only_listed_emails_may_sign_in(client, monkeypatch):
    from app import auth

    async def token(request):
        return {"userinfo": {"sub": "g-1", "email": "Eve@example.com", "name": "Eve"}}

    monkeypatch.setattr(auth.oauth.google, "authorize_access_token", token, raising=False)
    monkeypatch.setattr(auth.settings, "allowed_emails", "bob@example.com")
    assert client.get("/auth/callback", follow_redirects=False).headers["location"] == "/login?error=1"
    monkeypatch.setattr(auth.settings, "allowed_emails", "bob@example.com, eve@example.com")
    assert client.get("/auth/callback", follow_redirects=False).headers["location"] == "/"
    monkeypatch.setattr(auth.settings, "allowed_emails", "")
    assert client.get("/auth/callback", follow_redirects=False).headers["location"] == "/"


def test_pages_cannot_be_framed_by_other_sites(client):
    headers = client.get("/login").headers
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
