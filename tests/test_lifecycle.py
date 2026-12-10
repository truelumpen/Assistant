"""Things that end while work is still going on: a chat deleted under a reply,
a task that fails, a restart, an account that is deleted."""

import asyncio
import sqlite3
from datetime import UTC, datetime

import pytest

from app import chat, scheduler
from app.auth import sign_in
from app.config import Settings, settings
from app.db import SCHEMA, get_db, init_db
from app.plugins import computer
from app.tools import tasks

NOW = datetime(2999, 1, 1, 9, 0, 30, tzinfo=UTC)


def new_chat(user_id: int) -> int:
    with get_db() as db:
        return db.execute("INSERT INTO chats (user_id) VALUES (?) RETURNING id", (user_id,)).fetchone()["id"]


def delete_chat(chat_id: int) -> None:
    with get_db() as db:
        db.execute("DELETE FROM chats WHERE id = ?", (chat_id,))


def all_messages() -> list[tuple]:
    with get_db() as db:
        return [tuple(r) for r in db.execute(
            "SELECT chats.user_id, messages.content FROM messages JOIN chats ON chats.id = messages.chat_id")]


# ---------- A late reply never lands in another chat ----------


def test_a_reply_for_a_deleted_chat_is_dropped_and_its_id_is_not_reused(client, alice):
    bob = sign_in({"sub": "bob", "email": "bob@example.com"})
    old = new_chat(alice["id"])
    client.delete(f"/api/chats/{old}")
    # Bob's new chat, and Alice's own next one: neither gets the deleted chat's id.
    assert new_chat(bob) != old and new_chat(alice["id"]) != old

    assert chat.save_reply(old, alice["id"], "Alice's private reply", [], []) is False
    assert all_messages() == []


def test_a_reply_is_only_written_for_the_chats_owner(client, alice):
    bob = sign_in({"sub": "bob", "email": "bob@example.com"})
    bobs = new_chat(bob)
    assert chat.save_reply(bobs, alice["id"], "not Bob's", [], []) is False
    assert chat.save_reply(bobs, bob, "Bob's", [], []) is True
    assert all_messages() == [(bob, "Bob's")]


def test_a_chat_deleted_while_its_reply_streams_keeps_nothing(client, alice, fake_model, monkeypatch):
    chat_id = client.post("/api/chats").json()["id"]
    real = fake_model.stream_chat

    async def delete_meanwhile(messages, tools, think=False):
        delete_chat(chat_id)
        new_chat(alice["id"])  # the same user's next chat must not inherit the reply
        async for item in real(messages, tools, think):
            yield item

    monkeypatch.setattr(chat.llm, "stream_chat", delete_meanwhile)
    resp = client.post(f"/api/chats/{chat_id}/messages", json={"content": "Hi"})
    assert resp.status_code == 200 and all_messages() == []


def test_a_scheduled_reply_goes_to_a_new_chat_when_its_chat_was_deleted_meanwhile(client, alice, fake_model, monkeypatch):
    bob = sign_in({"sub": "bob", "email": "bob@example.com"})
    asked_in = new_chat(alice["id"])
    asyncio.run(tasks.schedule_task({**alice, "chat_id": asked_in}, "Private reminder", "2999-01-01 09:00"))
    real = fake_model.stream_chat

    async def delete_meanwhile(messages, tools, think=False):
        delete_chat(asked_in)
        new_chat(bob)
        async for item in real(messages, tools, think):
            yield item

    monkeypatch.setattr(scheduler.agent.llm, "stream_chat", delete_meanwhile)
    asyncio.run(scheduler.run_due(NOW))

    assert {owner for owner, _ in all_messages()} == {alice["id"]}  # nothing in Bob's chat
    assert len(all_messages()) == 2


def test_a_task_of_an_account_deleted_meanwhile_writes_nothing(client, alice, fake_model):
    row = {"id": 1, "user_id": alice["id"], "task": "x", "run_at": "2999-01-01 09:00:00", "chat_id": None}
    with get_db() as db:
        db.execute("DELETE FROM users WHERE id = ?", (alice["id"],))
    assert scheduler.post(alice, None, "⏰ x", "x", "reply", [], []) is None
    assert asyncio.run(scheduler.run_task(row, NOW)) is None
    assert all_messages() == []


def test_an_old_database_keeps_its_chats_when_ids_stop_being_reused(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", str(tmp_path / "old"))
    (tmp_path / "old").mkdir()
    old = sqlite3.connect(settings.db_path)
    old.executescript(SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "INTEGER PRIMARY KEY")
                      .replace("    outside_text INTEGER NOT NULL DEFAULT 0,\n", ""))
    old.execute("INSERT INTO users (id, google_sub, email, name) VALUES (1, 'a', 'a@example.com', 'A')")
    old.execute("INSERT INTO chats (id, user_id, title) VALUES (5, 1, 'five'), (9, 1, 'nine')")
    old.execute("INSERT INTO messages (chat_id, role, content) VALUES (5, 'user', 'kept'), (9, 'user', 'goes')")
    old.commit()
    old.close()

    init_db()
    init_db()  # starting again changes nothing

    with get_db() as db:
        assert [tuple(r) for r in db.execute("SELECT id, title FROM chats")] == [(5, "five"), (9, "nine")]
        db.execute("DELETE FROM chats WHERE id = 9")  # still takes its messages along
        assert [r[0] for r in db.execute("SELECT content FROM messages")] == ["kept"]
        assert db.execute("INSERT INTO chats (user_id) VALUES (1) RETURNING id").fetchone()[0] == 10


# ---------- Scheduled tasks: one failure costs one run ----------


def test_a_failing_task_does_not_lose_the_ones_behind_it(client, alice, fake_model, monkeypatch):
    asyncio.run(tasks.schedule_task(alice, "First", "2999-01-01 09:00"))
    asyncio.run(tasks.schedule_task(alice, "Second", "2999-01-01 09:00"))
    real, ran = scheduler.run_task, []

    async def first_fails(row, now):
        ran.append(row["task"])
        if row["task"] == "First":
            raise RuntimeError("simulated storage failure")
        return await real(row, now)

    monkeypatch.setattr(scheduler, "run_task", first_fails)
    asyncio.run(scheduler.run_due(NOW))

    assert ran == ["First", "Second"]
    said = [text for _, text in all_messages()]
    assert scheduler.INTERRUPTED in said and "Hello there!" in said  # the first is reported, the second ran
    assert client.get("/api/tasks").json() == []


def test_a_task_cut_off_by_a_restart_is_reported_not_run_again(client, alice, fake_model):
    asyncio.run(tasks.schedule_task(alice, "Send the report", "2999-01-01 09:00"))
    asyncio.run(tasks.schedule_task(alice, "Daily check", "2999-01-01 09:00", repeat="daily"))
    asyncio.run(tasks.schedule_task(alice, "Not started yet", "2999-01-01 09:00"))
    assert scheduler.claim_next(NOW)["task"] == "Send the report"
    assert scheduler.claim_next(NOW)["task"] == "Daily check"
    # ...and here the server restarts, mid-run.

    assert scheduler.recover_interrupted(NOW) == 2
    assert fake_model.seen == []  # neither was run a second time
    assert [text for _, text in all_messages()].count(scheduler.INTERRUPTED) == 2
    left = {t["task"]: t["when"] for t in client.get("/api/tasks").json()}
    assert left == {"Not started yet": "Tue 1 Jan, 09:00", "Daily check": "Wed 2 Jan, 09:00"}

    asyncio.run(scheduler.run_due(NOW))  # the one never attempted still runs
    assert len(fake_model.seen) == 1


def test_no_task_is_claimed_while_the_server_is_full(client, alice, fake_model, monkeypatch):
    asyncio.run(tasks.schedule_task(alice, "Later", "2999-01-01 09:00"))
    monkeypatch.setattr(scheduler.llm, "gate", scheduler.llm.GpuGate(max_parallel=1, max_waiting=0))
    scheduler.llm.gate.enter()
    asyncio.run(scheduler.run_due(NOW))
    assert fake_model.seen == [] and len(client.get("/api/tasks").json()) == 1
    scheduler.llm.gate.leave()
    asyncio.run(scheduler.run_due(NOW))
    assert len(fake_model.seen) == 1 and not scheduler.llm.gate.is_full()


# ---------- Deleting an account ----------


def test_a_failed_computer_wipe_is_reported_as_pending_and_tried_again(client, alice, monkeypatch):
    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    monkeypatch.setattr(settings, "manager_token", "t" * 40)
    working, wiped = [False], []

    async def wipe(user):
        if not working[0]:
            raise RuntimeError("the manager is down")
        wiped.append(user["id"])

    monkeypatch.setattr(computer, "wipe", wipe)
    assert client.delete("/api/me").json() == {"ok": True, "computer": "pending"}
    with get_db() as db:
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0  # the account itself is gone

    assert asyncio.run(chat.wipe_pending()) == 1  # still down: still owed
    working[0] = True
    assert asyncio.run(chat.wipe_pending()) == 0 and wiped == [alice["id"]]
    assert asyncio.run(chat.wipe_pending()) == 0 and wiped == [alice["id"]]  # done once, not again
    assert sign_in({"sub": "new", "email": "new@example.com"}) > alice["id"]  # the id stays retired


# ---------- Secrets ----------


@pytest.mark.parametrize("secret", ["", "short", "a" * 64])
def test_the_app_does_not_start_with_a_weak_session_secret(secret):
    with pytest.raises(ValueError, match="SESSION_SECRET"):
        Settings(_env_file=None, session_secret=secret)


def test_the_app_does_not_start_with_a_manager_but_no_token_or_a_broken_plugin_key():
    good = "kV3n9QxL7pR2sT8wY4zB6cD1fG5hJ0mN-aEiOu_XyZ"
    assert Settings(_env_file=None, session_secret=good, computer_manager_url="", plugin_key="").session_secret == good
    with pytest.raises(ValueError, match="MANAGER_TOKEN"):
        Settings(_env_file=None, session_secret=good, computer_manager_url="http://localhost:8200", manager_token="")
    with pytest.raises(ValueError, match="PLUGIN_KEY"):
        Settings(_env_file=None, session_secret=good, computer_manager_url="", plugin_key="not-a-key")
