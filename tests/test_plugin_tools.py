"""The account plugins' tools, against fake API responses shaped like the real ones."""

import asyncio
import base64
import json

import httpx
import pytest

from app.plugins import github, google, notion


@pytest.fixture
def fake_api(monkeypatch):
    """Answers every outgoing HTTP call from a {(method, url-suffix): response} table."""
    calls = []
    routes = {}

    def handler(request: httpx.Request):
        calls.append(request)
        for (method, suffix), body in routes.items():
            if request.method == method and request.url.path.endswith(suffix):
                if isinstance(body, str):  # a file's own content, not JSON
                    return httpx.Response(200, text=body)
                return httpx.Response(200, json=body)
        return httpx.Response(404, json={"message": "not found"})

    real = httpx.AsyncClient
    for module in (google, github, notion):
        monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def token(user_id, plugin_id, provider):
        return "test-token"

    for module in (google, github, notion):
        monkeypatch.setattr(module, "access_token", token)
    return routes, calls


USER = {"id": 1, "name": "Alice", "email": "alice@example.com"}


def test_calendar_lists_events(fake_api):
    routes, calls = fake_api
    routes[("GET", "/events")] = {"timeZone": "Europe/Berlin", "items": [
        {"id": "e1", "summary": "Standup", "start": {"dateTime": "2026-12-08T09:30:00+01:00"}},
        {"id": "e2", "summary": "Holiday", "start": {"date": "2026-12-24"}},
    ]}
    out = asyncio.run(google.calendar_events(USER, days=3))
    assert "Standup [id: e1]" in out and "2026-12-24 (all day)" in out
    assert calls[0].headers["authorization"] == "Bearer test-token"
    assert calls[0].url.params["singleEvents"] == "true"


def test_calendar_event_uses_the_calendars_time_zone(fake_api):
    routes, calls = fake_api
    routes[("GET", "/calendars/primary")] = {"timeZone": "America/Chicago"}
    routes[("POST", "/events")] = {"htmlLink": "https://calendar.google.com/event?eid=x"}
    out = asyncio.run(google.calendar_create_event(USER, "Dentist", "2026-12-08T15:00:00", "2026-12-08T16:00:00"))
    body = json.loads(calls[-1].content)
    assert body["start"] == {"dateTime": "2026-12-08T15:00:00", "timeZone": "America/Chicago"}
    assert out.startswith("Created:")


def test_gmail_read_finds_the_plain_text_part(fake_api):
    routes, _ = fake_api
    text = base64.urlsafe_b64encode(b"Lunch on Friday?").decode()
    routes[("GET", "/messages/m1")] = {"id": "m1", "payload": {
        "headers": [{"name": "From", "value": "bob@example.com"}, {"name": "Subject", "value": "Lunch"}],
        "mimeType": "multipart/alternative",
        "parts": [{"mimeType": "text/html", "body": {"data": "PGI+"}}, {"mimeType": "text/plain", "body": {"data": text}}],
    }}
    out = asyncio.run(google.gmail_read(USER, "m1"))
    assert "From: bob@example.com" in out and "Lunch on Friday?" in out


def test_gmail_send_builds_a_real_email(fake_api):
    routes, calls = fake_api
    routes[("POST", "/messages/send")] = {"id": "sent1"}
    asyncio.run(google.gmail_send(USER, "bob@example.com", "Hi", "See you at 3."))
    raw = base64.urlsafe_b64decode(json.loads(calls[-1].content)["raw"]).decode()
    assert "To: bob@example.com" in raw and "Subject: Hi" in raw and "See you at 3." in raw


def test_google_errors_reach_the_model_readably(fake_api):
    with pytest.raises(RuntimeError, match="not found|Google said"):
        asyncio.run(google.gmail_read(USER, "missing"))


def test_github_reads_a_file(fake_api):
    routes, _ = fake_api
    routes[("GET", "/contents/README.md")] = {"content": base64.b64encode(b"# Hello").decode()}
    assert asyncio.run(github.github_read_file(USER, "me/repo", "README.md")) == "# Hello"


def test_notion_reads_blocks_as_markdownish_text(fake_api):
    routes, calls = fake_api
    routes[("GET", "/children")] = {"results": [
        {"type": "heading_1", "heading_1": {"rich_text": [{"plain_text": "Plan"}]}},
        {"type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"plain_text": "Ship it"}]}},
    ]}
    assert asyncio.run(notion.notion_read_page(USER, "p1")) == "# Plan\n- Ship it"
    assert calls[0].headers["notion-version"] == notion.VERSION


# ---------- Drive ----------


def test_drive_reads_a_doc_as_plain_text(fake_api):
    routes, calls = fake_api
    routes[("GET", "/files/d1")] = {"mimeType": google.DOC, "name": "Plan"}
    routes[("GET", "/files/d1/export")] = "Step one."
    out = asyncio.run(google.drive_read(USER, "d1"))
    assert out == "Plan:\n\nStep one."
    assert calls[-1].url.params["mimeType"] == "text/plain"


def test_drive_creates_a_sheet_from_csv(fake_api):
    routes, calls = fake_api
    routes[("POST", "/upload/drive/v3/files")] = {"id": "s1", "name": "Budget", "webViewLink": "https://docs/s1"}
    out = asyncio.run(google.drive_create(USER, "Budget", "item,cost\nrent,900", kind="sheet"))
    assert out == "Created Budget: https://docs/s1 [id: s1]"
    sent = calls[-1]
    assert sent.url.params["uploadType"] == "multipart"
    body = sent.content.decode()
    # One part says what the file is, the other is its content.
    assert '"mimeType": "application/vnd.google-apps.spreadsheet"' in body
    assert "Content-Type: text/csv" in body and "rent,900" in body
    boundary = sent.headers["content-type"].split("boundary=")[1]
    assert body.endswith(f"--{boundary}--")


def test_drive_list_escapes_quotes_in_the_name(fake_api):
    routes, calls = fake_api
    routes[("GET", "/drive/v3/files")] = {"files": []}
    asyncio.run(google.drive_list(USER, name="Bob's notes"))
    assert calls[-1].url.params["q"] == "trashed = false and name contains 'Bob\\'s notes'"
