import os

# Settings are read at import time, so set them before the app is imported.
os.environ["SESSION_SECRET"] = "test-secret"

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
            "INSERT INTO users (google_sub, email, name) VALUES (?, ?, ?) "
            "ON CONFLICT (google_sub) DO UPDATE SET name = excluded.name "
            "RETURNING id, email, name, picture",
            (sub, f"{sub}@example.com", sub.title()),
        ).fetchone()
    return dict(row)


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    """Every test starts with an empty database of its own."""
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "test.db"))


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

    A round is a list of strings (text pieces) and dicts (tool calls). With no
    script it answers "Hello there!" in three pieces.
    """

    def __init__(self):
        self.rounds: list[list] = []
        self.seen: list[list[dict]] = []  # the messages sent on each call

    async def stream_chat(self, messages, tools):
        self.seen.append([dict(m) for m in messages])
        for item in self.rounds.pop(0) if self.rounds else ["Hello", " there", "!"]:
            if isinstance(item, str):
                yield "text", item
            else:
                yield "tool_call", item


@pytest.fixture
def fake_model(monkeypatch):
    model = FakeModel()
    monkeypatch.setattr(llm, "stream_chat", model.stream_chat)
    return model
