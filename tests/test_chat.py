import json

from app import llm
from app.auth import current_user
from app.main import app
from tests.conftest import make_user


def read_events(resp) -> list[dict]:
    return [json.loads(line[6:]) for line in resp.text.split("\n\n") if line.startswith("data: ")]


def test_logged_out_visitors_go_to_login(client):
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == "/login"
    assert client.get("/api/chats").status_code == 401


def test_reply_streams_and_is_saved(client, alice, fake_model):
    chat = client.post("/api/chats").json()

    resp = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi!"})
    events = read_events(resp)

    assert [e["text"] for e in events if e["type"] == "token"] == ["Hello", " there", "!"]
    assert events[-1] == {"type": "done", "title": "Hi!"}
    assert client.get(f"/api/chats/{chat['id']}/messages").json() == [
        {"role": "user", "content": "Hi!", "steps": [], "attachments": []},
        {"role": "assistant", "content": "Hello there!", "steps": [], "attachments": []},
    ]
    assert client.get("/api/chats").json() == [{"id": chat["id"], "title": "Hi!"}]


def test_model_gets_system_prompt_and_history(client, alice, fake_model):
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "First"})
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Second"})

    sent = fake_model.seen[-1]
    assert sent[0]["role"] == "system" and "Alice" in sent[0]["content"]
    assert [m["content"] for m in sent[1:]] == ["First", "Hello there!", "Second"]


def test_users_cannot_see_each_others_chats(client, alice, fake_model):
    chat = client.post("/api/chats").json()

    bob = make_user("bob")
    app.dependency_overrides[current_user] = lambda: bob

    assert client.get("/api/chats").json() == []
    assert client.get(f"/api/chats/{chat['id']}/messages").status_code == 404
    assert client.post(f"/api/chats/{chat['id']}/messages", json={"content": "x"}).status_code == 404
    assert client.delete(f"/api/chats/{chat['id']}").status_code == 404


def test_delete_chat_removes_it(client, alice, fake_model):
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi"})

    assert client.delete(f"/api/chats/{chat['id']}").json() == {"ok": True}
    assert client.get("/api/chats").json() == []


def test_busy_gpu_is_refused_without_saving(client, alice, fake_model, monkeypatch):
    chat = client.post("/api/chats").json()
    monkeypatch.setattr(llm.gate, "is_full", lambda: True)

    resp = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi"})

    assert resp.status_code == 503
    assert "High usage" in resp.json()["detail"]
    assert client.get(f"/api/chats/{chat['id']}/messages").json() == []


def test_model_failure_reports_error(client, alice, monkeypatch):
    async def broken(messages, tools):
        raise ConnectionError("ollama down")
        yield  # makes this an async generator

    monkeypatch.setattr(llm, "stream_chat", broken)
    chat = client.post("/api/chats").json()

    events = read_events(client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi"}))

    assert events == [{"type": "error", "message": "The model is unreachable right now."}]


def test_empty_message_is_rejected(client, alice):
    chat = client.post("/api/chats").json()
    assert client.post(f"/api/chats/{chat['id']}/messages", json={"content": ""}).status_code == 422


def test_delete_account_erases_everything(client, alice, fake_model):
    from app.db import get_db

    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi"})
    upload = client.post("/api/uploads", files={"file": ("a.txt", b"hello", "text/plain")}).json()

    assert client.delete("/api/me").json() == {"ok": True}

    with get_db() as db:
        for table in ("users", "chats", "messages", "uploads"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    from app.uploads import upload_dir
    assert not (upload_dir() / upload["id"]).exists()


def test_privacy_and_terms_are_public(client):
    assert "Limited Use" in client.get("/privacy").text
    assert client.get("/terms").status_code == 200


def test_the_prompt_lists_switched_off_plugins_so_the_assistant_can_point_to_them(client, alice, fake_model):
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "list my files"})
    system = fake_model.seen[-1][0]["content"]
    assert "- My computer:" in system  # needs pairing first, so it's off
    assert "- Web search:" not in system  # on by default

    client.put("/api/plugins/web", json={"enabled": False})
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "search something"})
    assert "- Web search:" in fake_model.seen[-1][0]["content"]
