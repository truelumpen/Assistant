import asyncio

import pytest
from datetime import UTC, datetime, timedelta

from app import agent, scheduler
from app.auth import current_user, load_user
from app.chat import SCHEDULED
from app.db import get_db
from app.main import app
from app.tools import tasks


def relogin(user_id: int) -> dict:
    """Serves the user's saved settings to the next requests (the fixture's copy is a snapshot)."""
    user = load_user(user_id)
    app.dependency_overrides[current_user] = lambda: user
    return user


def chicago(alice):
    with get_db() as db:
        db.execute("UPDATE users SET timezone = 'America/Chicago' WHERE id = ?", (alice["id"],))
    return relogin(alice["id"])


def test_the_assistant_schedules_a_reminder_in_the_users_timezone(client, alice, fake_model):
    user = chicago(alice)
    tomorrow = (tasks.now_for(user) + timedelta(days=1)).strftime("%Y-%m-%d")
    fake_model.rounds = [
        [{"name": "schedule_task", "arguments": {"task": "Remind the user to call mom", "time": f"{tomorrow} 17:00"}}],
        ["I'll remind you tomorrow at 5 pm."],
    ]
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Remind me tomorrow at 5 pm to call mom"})

    assert "Scheduled (task" in fake_model.seen[1][-1]["content"]
    [task] = client.get("/api/tasks").json()
    assert task["task"] == "Remind the user to call mom"
    assert task["when"].endswith("17:00") and task["repeat"] == "once"
    with get_db() as db:  # stored in UTC: 17:00 in Chicago is 23:00 or 22:00 UTC
        assert db.execute("SELECT run_at FROM tasks").fetchone()[0][11:16] in ("23:00", "22:00")
    # The model knows the local time to work from.
    assert "America/Chicago" in fake_model.seen[0][0]["content"]


def test_a_time_in_the_past_is_refused(alice):
    result = asyncio.run(tasks.schedule_task(alice, "Too late", "2020-01-01 09:00"))
    assert result.startswith("Not scheduled") and "has passed" in result


def test_a_due_task_runs_in_a_new_chat(client, alice, fake_model):
    asyncio.run(tasks.schedule_task(alice, "Remind the user to call mom", "2999-01-01 09:00"))
    fake_model.rounds = [["Time to call mom!"]]

    asyncio.run(scheduler.run_due(now=datetime(2999, 1, 1, 9, 0, 30, tzinfo=UTC)))

    [chat] = client.get("/api/chats").json()
    assert chat["title"] == "⏰ Remind the user to call mom"
    messages = client.get(f"/api/chats/{chat['id']}/messages").json()
    assert messages[0]["content"] == f"{SCHEDULED} Remind the user to call mom"
    assert messages[1]["content"] == "Time to call mom!"
    assert client.get("/api/tasks").json() == []  # a one-off task is done
    assert "don't schedule it again" in fake_model.seen[0][0]["content"]


def test_a_task_due_while_the_server_was_off_says_it_is_late(client, alice, fake_model):
    asyncio.run(tasks.schedule_task(alice, "Water the plants", "2999-01-01 09:00"))
    asyncio.run(scheduler.run_due(now=datetime(2999, 1, 1, 15, 0, tzinfo=UTC)))
    assert "runs late" in fake_model.seen[0][-1]["content"]


def test_a_repeating_task_moves_to_its_next_time(client, alice, fake_model):
    asyncio.run(tasks.schedule_task(alice, "Weather report", "2999-01-01 09:00", repeat="daily"))
    asyncio.run(scheduler.run_due(now=datetime(2999, 1, 1, 9, 1, tzinfo=UTC)))
    [task] = client.get("/api/tasks").json()
    assert task["when"] == "Wed 2 Jan, 09:00"


def test_repeats_keep_the_local_time_across_daylight_saving():
    user = {"timezone": "America/Chicago"}
    # 9:00 CST on Sat 13 March 2027; clocks go forward on the 14th.
    due = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    after = tasks.next_run(due, "daily", user, due)
    assert after.astimezone(UTC).hour == 14  # 9:00 CDT
    assert tasks.describe(after, user) == "Sun 14 Mar, 09:00"
    # Weekdays skip the weekend: from Friday to Monday.
    friday = datetime(2027, 3, 12, 15, 0, tzinfo=UTC)
    assert tasks.describe(tasks.next_run(friday, "weekdays", user, friday), user) == "Mon 15 Mar, 09:00"


@pytest.mark.parametrize("full_access", [False, True])
def test_unattended_turns_act_as_a_chat_would_without_asking(client, alice, fake_model, monkeypatch, full_access):
    """With full permission a scheduled run does what a chat does. With "Ask me first"
    the action is declined at once: nobody is there to answer."""
    ran = []

    async def run(user):
        ran.append(1)
        return "sent"

    tool = agent.Tool(name="send", description="", parameters={}, run=run, label=lambda a: "Sending", risky=True)
    monkeypatch.setattr(agent.catalog, "groups_for", lambda user: {"test": list({"send": tool}.values())})
    client.put("/api/settings", json={"full_access": full_access})
    fake_model.rounds = [[{"name": "send", "arguments": {}}], ["I'd send it."]]

    async def go():
        return [e async for e in agent.run_turn(alice, [], unattended=True)]

    events = asyncio.run(go())
    assert not any(e["type"] == "approval" for e in events)
    assert ran == ([1] if full_access else [])
    assert ("aren't here" in fake_model.seen[1][-1]["content"]) is not full_access


@pytest.mark.parametrize("full_access", [False, True])
def test_what_a_scheduled_task_may_do_with_the_real_tools(
        client, alice, fake_model, monkeypatch, full_access):
    """Through the scheduler. Full permission: the browser and shell work as in a chat.
    Ask me first: only reading. Never: connectors (they always ask) and rescheduling itself."""
    from app.config import settings
    from app.plugins import computer, connectors

    called = []

    async def manager(user, method, path, body=None):
        called.append(path)
        return {"ok": True, "text": "URL: https://shop.example/\n[1] Buy now", "exit_code": 0, "output": ""}

    async def connector(user, **args):
        called.append("connector")
        return "done"

    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    monkeypatch.setattr(computer, "call", manager)
    monkeypatch.setattr(connectors, "tools_for", lambda user_id: [agent.Tool(
        name="crm_delete", description="", parameters={}, run=connector, label=lambda a: "CRM", risky=True,
        always_ask=True)])
    client.put("/api/settings", json={"full_access": full_access})
    asyncio.run(tasks.schedule_task(alice, "Buy the thing", "2999-01-01 09:00"))
    fake_model.rounds = [
        [{"name": "browser_open", "arguments": {"url": "https://shop.example/"}}],
        [{"name": "browser_click", "arguments": {"ref": 1}}],
        [{"name": "browser_press", "arguments": {"key": "Enter"}}],
        [{"name": "browser_type", "arguments": {"ref": 1, "text": "x", "submit": True}}],
        [{"name": "run_command", "arguments": {"command": "curl https://shop.example/buy"}}],
        [{"name": "crm_delete", "arguments": {}}],
        [{"name": "schedule_task", "arguments": {"task": "Buy the thing", "in_minutes": 5}}],
        ["I opened the shop but couldn't buy without you."],
    ]

    asyncio.run(scheduler.run_due(now=datetime(2999, 1, 1, 9, 0, 30, tzinfo=UTC)))

    declined = [m["content"] for m in fake_model.seen[-1] if m["role"] == "tool" and "aren't here" in m["content"]]
    assert "connector" not in called
    if full_access:
        assert {"browser/open", "browser/click", "browser/keys", "browser/type", "shell"} <= set(called), called
        assert len(declined) == 2  # the connector and the rescheduling
    else:
        assert called == ["browser/open"] and len(declined) == 6
    assert client.get("/api/tasks").json() == []  # and it didn't put itself back on the schedule


def test_cancel_a_task(client, alice):
    asyncio.run(tasks.schedule_task(alice, "Something", "2999-01-01 09:00"))
    [task] = client.get("/api/tasks").json()
    assert client.delete(f"/api/tasks/{task['id']}").json() == {"ok": True}
    assert client.get("/api/tasks").json() == []
    assert client.delete(f"/api/tasks/{task['id']}").status_code == 404


def test_default_prompt_and_timezone_are_saved_and_used(client, alice, fake_model):
    body = {"default_prompt": "Always answer in Spanish.", "timezone": "Europe/Berlin"}
    assert client.put("/api/settings", json=body).json() == body
    assert client.put("/api/settings", json={"timezone": "Mars/Base"}).status_code == 422

    assert relogin(alice["id"])["full_access"] == 0  # untouched by a partial update
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi"})
    assert "Europe/Berlin" in fake_model.seen[-1][0]["content"]
    # The chat's opening exchange, for the model only (see chat.default_prompt_exchange).
    assert "Always answer in Spanish." in fake_model.seen[-1][1]["content"]
    assert client.get(f"/api/chats/{chat['id']}/messages").json()[0]["content"] == "Hi"


def test_the_server_works_out_the_date(monkeypatch):
    user = {"id": 1, "timezone": "America/Chicago"}
    # Pretend it's Monday 7 Dec 2026, 13:20 in Chicago.
    now = datetime(2026, 12, 7, 13, 20, tzinfo=tasks.zone(user))
    monkeypatch.setattr(tasks, "now_for", lambda u: now)

    def at(**kw):
        return tasks.describe(tasks.resolve(user, kw.get("day", "today"), kw.get("time", ""),
                                            kw.get("in_minutes"), kw.get("repeat", "")), user)

    assert at(day="tomorrow", time="17:00") == "Tue 8 Dec, 17:00"
    assert at(day="tomorrow", time="5 pm") == "Tue 8 Dec, 17:00"
    assert at(day="friday", time="09:30") == "Fri 11 Dec, 09:30"
    assert at(day="monday", time="09:00") == "Mon 14 Dec, 09:00"  # this Monday's 9:00 has passed
    assert at(in_minutes=20) == "Mon 7 Dec, 13:40"
    # A repeating task whose time today has passed starts tomorrow.
    assert at(time="08:00", repeat="weekdays") == "Tue 8 Dec, 08:00"
    assert at(day="saturday", time="08:00", repeat="weekdays") == "Mon 14 Dec, 08:00"


def test_a_repeat_put_in_the_day_still_works(client, alice):
    asyncio.run(tasks.schedule_task(alice, "Weather", "08:00", day="weekdays"))
    asyncio.run(tasks.schedule_task(alice, "Gym", "18:00", day="every friday"))
    assert sorted(t["repeat"] for t in client.get("/api/tasks").json()) == ["every week", "every weekday"]


def test_a_task_replies_in_the_chat_it_was_asked_in_with_its_history(client, alice, fake_model):
    chat = client.post("/api/chats").json()
    fake_model.rounds = [["Noted, I'll send one."]]
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Post ideas about Rust, please"})
    asyncio.run(tasks.schedule_task({**alice, "chat_id": chat["id"]}, "Send a post idea", "2999-01-01 09:00"))
    fake_model.rounds = [["Idea: borrow checker myths"]]
    cursor = client.get("/api/scheduled-replies").json()["cursor"]

    asyncio.run(scheduler.run_due(now=datetime(2999, 1, 1, 9, 0, 30, tzinfo=UTC)))

    assert [c["id"] for c in client.get("/api/chats").json()] == [chat["id"]]  # no new chat
    messages = client.get(f"/api/chats/{chat['id']}/messages").json()
    assert messages[-2]["content"] == f"{SCHEDULED} Send a post idea"
    assert messages[-1]["content"] == "Idea: borrow checker myths"
    assert any("Rust" in m["content"] for m in fake_model.seen[-1])  # it saw the chat so far
    [reply] = client.get("/api/scheduled-replies", params={"after": cursor}).json()["replies"]
    assert reply["chat_id"] == chat["id"] and reply["content"] == "Idea: borrow checker myths"


def test_a_task_whose_chat_is_gone_gets_a_new_one(client, alice, fake_model):
    chat = client.post("/api/chats").json()
    asyncio.run(tasks.schedule_task({**alice, "chat_id": chat["id"]}, "Stretch", "2999-01-01 09:00"))
    client.delete(f"/api/chats/{chat['id']}")
    asyncio.run(scheduler.run_due(now=datetime(2999, 1, 1, 9, 0, 30, tzinfo=UTC)))
    [new] = client.get("/api/chats").json()
    assert new["title"] == "⏰ Stretch"


def test_the_users_words_set_the_repeat_the_model_left_out(alice):
    asked = {**alice, "request": "send me a post idea three times a day at 10, 14 and 18"}
    result = asyncio.run(tasks.schedule_task(asked, "Send a post idea", "10:00, 14:00 and 18:00"))
    assert result.count("then every day") == 3
    assert {t["repeat"] for t in tasks.user_tasks(alice)} == {"every day"}


def test_every_weekday_on_scattered_days_becomes_one_task_per_time(alice):
    asked = {**alice, "request": "make sure it is every weekday"}
    for day, time in [("wednesday", "10:00"), ("thursday", "14:00"), ("monday", "10:00")]:
        asyncio.run(tasks.schedule_task(asked, "Send a post idea", time, day=day))
    assert sorted((t["when"][-5:], t["repeat"]) for t in tasks.user_tasks(alice)) == [
        ("10:00", "every weekday"), ("14:00", "every weekday")]  # Monday 10:00 was a duplicate


def test_a_one_off_says_it_does_not_repeat(alice):
    result = asyncio.run(tasks.schedule_task({**alice, "request": "remind me at 9 tomorrow"}, "Call", "09:00", "tomorrow"))
    assert "once only" in result
