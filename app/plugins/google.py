"""Google Calendar, Gmail and Drive tools, calling Google's REST APIs with the user's token."""

import base64
import json
import os
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import httpx

from app.plugins.oauth import access_token
from app.tools.base import Tool

CALENDAR = "https://www.googleapis.com/calendar/v3/calendars/primary"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
DRIVE = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
BODY_CHARS = 6_000


async def _request(user: dict, plugin_id: str, method: str, url: str, headers: dict | None = None,
                   **kwargs) -> httpx.Response:
    token = await access_token(user["id"], plugin_id, "google")
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.request(
            method, url, headers={"Authorization": f"Bearer {token}", **(headers or {})}, **kwargs
        )
    if resp.status_code >= 400:
        # Google's error message is the most useful thing the model can tell the user.
        try:
            message = resp.json().get("error", {}).get("message", "")
        except ValueError:
            message = resp.text[:200]
        raise RuntimeError(f"Google said: {message or resp.status_code}")
    return resp


async def _google(user: dict, plugin_id: str, method: str, url: str, **kwargs) -> dict:
    resp = await _request(user, plugin_id, method, url, **kwargs)
    return resp.json() if resp.content else {}


# ---------- Calendar ----------


async def _calendar_zone(user: dict) -> str:
    """The calendar's own time zone, so "15:00" means 15:00 where the user lives."""
    return (await _google(user, "google_calendar", "GET", CALENDAR))["timeZone"]


async def calendar_events(user: dict, days: int = 7, start: str = "") -> str:
    begin = datetime.fromisoformat(start).astimezone(timezone.utc) if start else datetime.now(timezone.utc)
    data = await _google(
        user, "google_calendar", "GET", f"{CALENDAR}/events",
        params={
            "timeMin": begin.isoformat(),
            "timeMax": (begin + timedelta(days=days)).isoformat(),
            "singleEvents": "true",  # expands repeating events into their dates
            "orderBy": "startTime",
            "maxResults": 50,
        },
    )
    events = data.get("items", [])
    if not events:
        return "No events in that period."
    lines = []
    for e in events:
        when = e["start"].get("dateTime") or e["start"].get("date") + " (all day)"
        lines.append(f"- {when}: {e.get('summary', '(no title)')} [id: {e['id']}]")
    return f"Time zone: {data.get('timeZone')}\n" + "\n".join(lines)


async def calendar_create_event(
    user: dict, title: str, start: str, end: str, description: str = "", attendees: list[str] | None = None
) -> str:
    zone = await _calendar_zone(user)
    event = await _google(
        user, "google_calendar", "POST", f"{CALENDAR}/events",
        json={
            "summary": title,
            "description": description,
            "start": {"dateTime": start, "timeZone": zone},
            "end": {"dateTime": end, "timeZone": zone},
            "attendees": [{"email": a} for a in attendees or []],
        },
    )
    return f"Created: {event.get('htmlLink')}"


async def calendar_delete_event(user: dict, event_id: str) -> str:
    await _google(user, "google_calendar", "DELETE", f"{CALENDAR}/events/{event_id}")
    return "Deleted."


CALENDAR_TOOLS = [
    Tool(
        name="calendar_events",
        description="List the user's Google Calendar events, from `start` (ISO date, default now) for `days` days.",
        parameters={
            "type": "object",
            "properties": {
                "days": {"type": "integer", "description": "How many days to look ahead (default 7)"},
                "start": {"type": "string", "description": "ISO date or datetime, e.g. 2026-12-08"},
            },
        },
        run=calendar_events,
        label=lambda args: "Checking your calendar",
    ),
    Tool(
        name="calendar_create_event",
        description=(
            "Create a Google Calendar event. Times are local ISO datetimes without offset, "
            "e.g. 2026-12-08T15:00:00."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "start": {"type": "string", "description": "e.g. 2026-12-08T15:00:00"},
                "end": {"type": "string", "description": "e.g. 2026-12-08T16:00:00"},
                "description": {"type": "string"},
                "attendees": {"type": "array", "items": {"type": "string"}, "description": "Emails to invite"},
            },
            "required": ["title", "start", "end"],
        },
        run=calendar_create_event,
        label=lambda args: f"Adding “{args.get('title', 'event')}” to your calendar",
        risky=True,
    ),
    Tool(
        name="calendar_delete_event",
        description="Delete a Google Calendar event by its id (from calendar_events).",
        parameters={"type": "object", "properties": {"event_id": {"type": "string"}}, "required": ["event_id"]},
        run=calendar_delete_event,
        label=lambda args: "Deleting a calendar event",
        risky=True,
    ),
]


# ---------- Gmail ----------


def _header(message: dict, name: str) -> str:
    for h in message.get("payload", {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def _plain_text(part: dict) -> str:
    """The first text/plain part of a (possibly nested) email, decoded."""
    if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="replace")
    for child in part.get("parts", []):
        if text := _plain_text(child):
            return text
    return ""


async def gmail_search(user: dict, query: str = "", limit: int = 10) -> str:
    found = await _google(
        user, "gmail", "GET", f"{GMAIL}/messages", params={"q": query, "maxResults": min(limit, 20)}
    )
    lines = []
    for ref in found.get("messages", []):
        m = await _google(
            user, "gmail", "GET", f"{GMAIL}/messages/{ref['id']}",
            params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]},
        )
        lines.append(
            f"- [{m['id']}] {_header(m, 'Date')} | From: {_header(m, 'From')} | "
            f"{_header(m, 'Subject')}\n  {m.get('snippet', '')}"
        )
    return "\n".join(lines) or "No emails found."


async def gmail_read(user: dict, message_id: str) -> str:
    m = await _google(user, "gmail", "GET", f"{GMAIL}/messages/{message_id}", params={"format": "full"})
    body = _plain_text(m["payload"]) or m.get("snippet", "")
    if len(body) > BODY_CHARS:
        body = body[:BODY_CHARS] + "\n[email cut off here]"
    return (
        f"From: {_header(m, 'From')}\nTo: {_header(m, 'To')}\nDate: {_header(m, 'Date')}\n"
        f"Subject: {_header(m, 'Subject')}\n\n{body}"
    )


async def gmail_send(user: dict, to: str, subject: str, body: str) -> str:
    email = EmailMessage()
    email["To"] = to
    email["Subject"] = subject
    email.set_content(body)
    raw = base64.urlsafe_b64encode(email.as_bytes()).decode()
    await _google(user, "gmail", "POST", f"{GMAIL}/messages/send", json={"raw": raw})
    return "Sent."


GMAIL_TOOLS = [
    Tool(
        name="gmail_search",
        description=(
            "Search the user's Gmail with Gmail search syntax, e.g. 'is:unread', "
            "'from:anna newer_than:7d'. Empty query lists the latest emails."
        ),
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer", "description": "Max 20"}},
        },
        run=gmail_search,
        label=lambda args: "Searching your inbox",
    ),
    Tool(
        name="gmail_read",
        description="Read one email in full, by its id from gmail_search.",
        parameters={"type": "object", "properties": {"message_id": {"type": "string"}}, "required": ["message_id"]},
        run=gmail_read,
        label=lambda args: "Reading an email",
    ),
    Tool(
        name="gmail_send",
        description="Send an email from the user's Gmail account.",
        parameters={
            "type": "object",
            "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}},
            "required": ["to", "subject", "body"],
        },
        run=gmail_send,
        label=lambda args: f"Sending an email to {args.get('to', '')}",
        risky=True,
    ),
]


# ---------- Drive ----------
# The drive.file scope: Assistant only sees files it created itself. That keeps
# the rest of the user's Drive private, and Google needs no security audit for it.

DOC = "application/vnd.google-apps.document"
SHEET = "application/vnd.google-apps.spreadsheet"
# What we upload, per kind of file. Drive turns text into a Doc and CSV into a Sheet.
KINDS = {"doc": (DOC, "text/plain"), "sheet": (SHEET, "text/csv"), "text": ("text/plain", "text/plain")}
FILE_FIELDS = "id,name,mimeType,modifiedTime,webViewLink"


async def drive_list(user: dict, name: str = "") -> str:
    query = "trashed = false"
    if name:
        query += " and name contains '{}'".format(name.replace("\\", "").replace("'", "\\'"))
    data = await _google(
        user, "google_drive", "GET", DRIVE,
        params={"q": query, "orderBy": "modifiedTime desc", "pageSize": 30, "fields": f"files({FILE_FIELDS})"},
    )
    files = data.get("files", [])
    if not files:
        return "No files yet. (Assistant only sees files it created in the user's Drive.)"
    return "\n".join(
        f"- {f['name']} ({f['mimeType'].rsplit('.', 1)[-1]}, changed {f['modifiedTime'][:10]}) "
        f"[id: {f['id']}] {f.get('webViewLink', '')}"
        for f in files
    )


async def drive_read(user: dict, file_id: str) -> str:
    meta = await _google(user, "google_drive", "GET", f"{DRIVE}/{file_id}", params={"fields": "mimeType,name"})
    kind = meta["mimeType"]
    if kind == DOC:
        resp = await _request(user, "google_drive", "GET", f"{DRIVE}/{file_id}/export",
                              params={"mimeType": "text/plain"})
    elif kind == SHEET:
        resp = await _request(user, "google_drive", "GET", f"{DRIVE}/{file_id}/export",
                              params={"mimeType": "text/csv"})
    elif kind.startswith("text/") or kind in ("application/json", "text/csv"):
        resp = await _request(user, "google_drive", "GET", f"{DRIVE}/{file_id}", params={"alt": "media"})
    else:
        return f"{meta['name']} is a {kind} file, which can't be read as text."
    text = resp.text
    if len(text) > BODY_CHARS:
        text = text[:BODY_CHARS] + "\n[file cut off here]"
    return f"{meta['name']}:\n\n{text}"


def _multipart(metadata: dict, content: str, content_type: str) -> tuple[bytes, str]:
    """Drive's upload format: the file's details and its content in one request."""
    boundary = "assistant-" + base64.urlsafe_b64encode(os.urandom(12)).decode()
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(metadata)}\r\n"
        f"--{boundary}\r\nContent-Type: {content_type}; charset=UTF-8\r\n\r\n{content}\r\n"
        f"--{boundary}--"
    )
    return body.encode(), f"multipart/related; boundary={boundary}"


async def drive_create(user: dict, name: str, content: str, kind: str = "doc") -> str:
    drive_type, upload_type = KINDS.get(kind, KINDS["doc"])
    body, content_type = _multipart({"name": name, "mimeType": drive_type}, content, upload_type)
    made = await _google(
        user, "google_drive", "POST", DRIVE_UPLOAD,
        params={"uploadType": "multipart", "fields": FILE_FIELDS},
        headers={"Content-Type": content_type}, content=body,
    )
    return f"Created {made['name']}: {made.get('webViewLink', '')} [id: {made['id']}]"


async def drive_update(user: dict, file_id: str, content: str) -> str:
    meta = await _google(user, "google_drive", "GET", f"{DRIVE}/{file_id}", params={"fields": "mimeType"})
    upload_type = "text/csv" if meta["mimeType"] == SHEET else "text/plain"
    made = await _google(
        user, "google_drive", "PATCH", f"{DRIVE_UPLOAD}/{file_id}",
        params={"uploadType": "media", "fields": FILE_FIELDS},
        headers={"Content-Type": f"{upload_type}; charset=UTF-8"}, content=content.encode(),
    )
    return f"Updated {made['name']}: {made.get('webViewLink', '')}"


FILE_ID = {"type": "string", "description": "The file's id, from drive_list or drive_create"}

DRIVE_TOOLS = [
    Tool(
        name="drive_list",
        description="List the files Assistant has made in the user's Google Drive, newest first.",
        parameters={
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Only files whose name contains this"}},
        },
        run=drive_list,
        label=lambda args: "Looking in your Drive",
    ),
    Tool(
        name="drive_read",
        description="Read a Google Doc, Sheet (as CSV) or text file from the user's Drive.",
        parameters={"type": "object", "properties": {"file_id": FILE_ID}, "required": ["file_id"]},
        run=drive_read,
        label=lambda args: "Reading a file from your Drive",
    ),
    Tool(
        name="drive_create",
        description=(
            "Save something to the user's Google Drive. kind 'doc' makes a Google Doc from plain text, "
            "'sheet' makes a Google Sheet from CSV, 'text' a plain text file. Returns its link."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "File name"},
                "content": {"type": "string", "description": "Plain text, or CSV for a sheet"},
                "kind": {"type": "string", "enum": ["doc", "sheet", "text"]},
            },
            "required": ["name", "content"],
        },
        run=drive_create,
        label=lambda args: f"Saving “{args.get('name', 'a file')}” to your Drive",
        risky=True,
    ),
    Tool(
        name="drive_update",
        description="Replace the whole content of a file Assistant made earlier (text, or CSV for a sheet).",
        parameters={
            "type": "object",
            "properties": {"file_id": FILE_ID, "content": {"type": "string"}},
            "required": ["file_id", "content"],
        },
        run=drive_update,
        label=lambda args: "Updating a file in your Drive",
        risky=True,
    ),
]
