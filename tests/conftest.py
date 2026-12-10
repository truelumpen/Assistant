import os

# Settings are read at import time, so set them before the app is imported.
os.environ["SESSION_SECRET"] = "test-secret-only-for-the-test-suite-0123456789"
os.environ["SCHEDULER"] = "false"  # tests run scheduled tasks by hand
os.environ["PLUGIN_KEY"] = "Pq9k3J8V0m0u0Yx3mJm1o1Uu8o0c3c5Qm7S4bXyGx0A="  # a test-only Fernet key

import pytest
from fastapi.testclient import TestClient

from app import llm
from app.auth import current_user
from app.config import settings
from app.db import get_db
from app.main import app


def make_user(sub: str) -> dict:
    with get_db() as db:
        row = db.execute(
            "INSERT INTO users (google_sub, email, name, full_access) VALUES (?, ?, ?, 0) "  # ask mode: approvals are what the tests check
            "ON CONFLICT (google_sub) DO UPDATE SET name = excluded.name "
            "RETURNING id, email, name, picture, full_access, default_prompt, timezone",
            (sub, f"{sub}@example.com", sub.title()),
        ).fetchone()
    return dict(row)


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    """Every test starts with an empty database of its own, and with no plugin
    keys: a developer's own .env mustn't change what the tests see."""
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    for key in ("google_client_id", "github_client_id", "notion_client_id", "telegram_bot_token",
                "google_maps_key", "computer_manager_url"):
        monkeypatch.setattr(settings, key, "")


@pytest.fixture
def client():
    with TestClient(app) as c:  # `with` runs the lifespan, which creates the tables
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def alice(client):
    user = make_user("alice")
    app.dependency_overrides[current_user] = lambda: user
    return user


class FakeModel:
    """Stands in for Ollama. Plays one scripted round per call to the model.

    A round is a list of strings (text pieces), dicts (tool calls), tuples
    (sent as they are, e.g. ("done", {...})) and exceptions (raised at that point). With no script it answers "Hello there!"
    in three pieces.
    """

    def __init__(self):
        self.rounds: list[list] = []
        self.seen: list[list[dict]] = []  # the messages sent on each call
        self.tool_names: list[list[str]] = []  # the tools offered on each call

    async def stream_chat(self, messages, tools, think=False):
        self.think = think
        self.seen.append([dict(m) for m in messages])
        self.tool_names.append([t["function"]["name"] for t in tools])
        for item in self.rounds.pop(0) if self.rounds else ["Hello", " there", "!"]:
            if isinstance(item, Exception):
                raise item
            if isinstance(item, str):
                yield "text", item
            elif isinstance(item, tuple):
                yield item  # e.g. ("done", {"reason": "length"})
            else:
                yield "tool_call", item


@pytest.fixture
def fake_model(monkeypatch):
    model = FakeModel()
    monkeypatch.setattr(llm, "stream_chat", model.stream_chat)
    return model


def tools_for(user: dict) -> dict:
    """Every tool the user has, by name. Only the tests want them this way."""
    from app.plugins.registry import groups_for

    return {t.name: t for tools in groups_for(user).values() for t in tools}
