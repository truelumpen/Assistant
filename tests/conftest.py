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


@pytest.fixture
def fake_model(monkeypatch):
    """Replaces Ollama with a model that always answers 'Hello there!' in three pieces."""
    seen = []

    async def stream_chat(messages):
        seen.append(messages)
        for piece in ["Hello", " there", "!"]:
            yield piece

    monkeypatch.setattr(llm, "stream_chat", stream_chat)
    return seen
