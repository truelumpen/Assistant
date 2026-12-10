import json

from app import llm
from app.auth import current_user, load_user
from app.chat import LOOK_IT_UP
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


def test_delete_chat_removes_its_files_and_screenshots(client, alice, fake_model):
    import json

    from app.db import get_db
    from app.uploads import save_file, upload_dir

    chat = client.post("/api/chats").json()
    other = client.post("/api/chats").json()
    sent = client.post("/api/uploads", files={"file": ("a.txt", b"hello", "text/plain")}).json()["id"]
    kept = client.post("/api/uploads", files={"file": ("b.txt", b"hello", "text/plain")}).json()["id"]
    shot = save_file(alice["id"], "screenshot.jpg", "image", "image/jpeg", b"jpg")
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Read", "attachments": [sent]})
    client.post(f"/api/chats/{other['id']}/messages", json={"content": "Read", "attachments": [kept]})
    with get_db() as db:
        db.execute("UPDATE messages SET steps = ? WHERE chat_id = ? AND role = 'assistant'",
                   (json.dumps([{"label": "Screenshot", "image": shot}]), chat["id"]))

    client.delete(f"/api/chats/{chat['id']}")

    with get_db() as db:
        left = {r["id"] for r in db.execute("SELECT id FROM uploads")}
    assert left == {kept}
    assert not (upload_dir() / sent).exists() and not (upload_dir() / shot).exists()
    assert (upload_dir() / kept).exists()


def test_busy_gpu_is_refused_without_saving(client, alice, fake_model, monkeypatch):
    chat = client.post("/api/chats").json()
    monkeypatch.setattr(llm.gate, "is_full", lambda: True)

    resp = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi"})

    assert resp.status_code == 503
    assert "High usage" in resp.json()["detail"]
    assert client.get(f"/api/chats/{chat['id']}/messages").json() == []


def test_model_failure_reports_error(client, alice, monkeypatch):
    async def broken(messages, tools, think=False):
        raise ConnectionError("ollama down")
        yield  # makes this an async generator

    monkeypatch.setattr(llm, "stream_chat", broken)
    chat = client.post("/api/chats").json()

    events = read_events(client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi"}))

    assert events == [{"type": "error", "message": "The model is unreachable right now."}]


def test_empty_message_is_rejected(client, alice):
    chat = client.post("/api/chats").json()
    assert client.post(f"/api/chats/{chat['id']}/messages", json={"content": ""}).status_code == 422


def test_delete_account_erases_everything(client, alice, fake_model, monkeypatch):
    from app.config import settings
    from app.db import get_db
    from app.plugins import computer

    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi"})
    upload = client.post("/api/uploads", files={"file": ("a.txt", b"hello", "text/plain")}).json()

    wiped = []

    async def wipe(user):
        wiped.append(user["id"])

    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    monkeypatch.setattr(computer, "wipe", wipe)
    assert client.delete("/api/me").json() == {"ok": True, "computer": "erased"}
    assert wiped == [alice["id"]]  # the cloud computer's saved disk goes too

    with get_db() as db:
        for table in ("users", "chats", "messages", "uploads"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    from app.uploads import upload_dir
    assert not (upload_dir() / upload["id"]).exists()

    # The next account doesn't get the deleted id: an old session cookie holding it
    # would otherwise open the new account.
    from app.auth import sign_in
    assert sign_in({"sub": "new", "email": "new@example.com"}) > alice["id"]


def test_privacy_and_terms_are_public(client):
    assert "Limited Use" in client.get("/privacy").text
    assert client.get("/terms").status_code == 200


def test_the_prompt_lists_switched_off_plugins_so_the_assistant_can_point_to_them(client, alice, fake_model):
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "list my files"})
    system = fake_model.seen[-1][0]["content"]
    assert "Switched off by the user: My computer." in system  # needs pairing first

    client.put("/api/plugins/memory", json={"enabled": False})
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "remember this"})
    assert "Switched off by the user: Memory, My computer." in fake_model.seen[-1][0]["content"]


def test_pages_load_static_files_from_a_versioned_folder(client):
    from app.main import VERSION, page

    assert f'src="/static/{VERSION}/js/main.js"' in page("index.html").body.decode()
    assert f'href="/static/{VERSION}/style.css"' in client.get("/login").text
    assert client.get(f"/static/{VERSION}/js/examples.js").status_code == 200


def test_fact_questions_carry_a_look_it_up_note_for_the_model_only(client, alice, fake_model):
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "How many Thor movies are there?"})
    assert fake_model.seen[-1][-1]["content"].endswith(LOOK_IT_UP)
    assert client.get(f"/api/chats/{chat['id']}/messages").json()[0]["content"] == "How many Thor movies are there?"

    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Write merge sort"})
    assert "Note from the app" not in fake_model.seen[-1][-1]["content"]


def test_search_finds_chats_by_title_and_message_text(client, alice, fake_model):
    first = client.post("/api/chats").json()
    client.post(f"/api/chats/{first['id']}/messages", json={"content": "Plan a trip to Palo Alto"})
    other = client.post("/api/chats").json()
    client.post(f"/api/chats/{other['id']}/messages", json={"content": "Hi"})

    found = client.get("/api/search", params={"q": "palo alto"}).json()
    assert [c["id"] for c in found] == [first["id"]]
    assert "Palo Alto" in found[0]["snippet"]
    assert client.get("/api/search", params={"q": "%"}).json() == []  # a wildcard is just a character
    assert client.get("/api/search", params={"q": ""}).json() == []

    # Nobody else's chats.
    from tests.conftest import make_user
    bob = make_user("bob")
    app.dependency_overrides[current_user] = lambda: bob
    assert client.get("/api/search", params={"q": "palo"}).json() == []


def test_cloud_computer_requests_carry_a_browser_note(client, alice, fake_model):
    from app.chat import BROWSER_NOTE, HAND_OVER
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Go to example.com and let me log in"})
    assert fake_model.seen[-1][-1]["content"].endswith(BROWSER_NOTE + HAND_OVER)
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Log in as bob on example.com"})
    assert fake_model.seen[-1][-1]["content"].endswith(BROWSER_NOTE)


def test_notes_go_only_where_they_fit():
    from app.chat import BROWSER_NOTE, HAND_OVER, LOOK_IT_UP, look_it_up

    def note(text):
        message = {"role": "user", "content": text}
        look_it_up(message)
        return message["content"][len(text):]

    assert note("Go to github.com and let me sign in") == BROWSER_NOTE + HAND_OVER
    assert note("Use the cloud computer to check the forecast on weather.gov") == BROWSER_NOTE
    assert note("With the cloud computer, log in to shop.example as bob") == BROWSER_NOTE
    assert note("How do I log in to my bank account?") == ""
    assert note("Remind me tomorrow to sign in to example.com") == ""
    assert note("How many Thor movies are there?") == LOOK_IT_UP


def test_a_browsing_turn_offers_no_page_reading_tools(client, alice, fake_model, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Use the cloud computer to check weather.gov"})
    assert "browser_open" in fake_model.tool_names[-1] and "web_search" not in fake_model.tool_names[-1]
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "What's new in AI?"})
    assert "web_search" in fake_model.tool_names[-1]


def test_reasoning_setting_reaches_the_model(client, alice, fake_model):
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi"})
    assert fake_model.think is False  # fast responses unless asked

    assert client.put("/api/settings", json={"reasoning": True}).json() == {"reasoning": True}
    alice.update(load_user(alice["id"]))  # the fixture's copy is read once; real requests reload it
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi again"})
    assert fake_model.think is True
