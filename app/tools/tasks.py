"""Scheduled tasks: the assistant saves a task with a time, and app/scheduler.py
runs it then, in a new chat, as if the user had just asked.

Times are written and shown in the user's timezone (their browser reports it)
and stored in UTC. A repeating task keeps its wall-clock time across daylight
saving changes: "daily at 9:00" stays 9:00.
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.db import get_db
from app.tools.base import Tool

MAX_TASKS = 50  # per user
STORED = "%Y-%m-%d %H:%M:%S"  # how run_at is stored: UTC, sorts as text
REPEATS = {"": "once", "daily": "every day", "weekdays": "every weekday", "weekly": "every week"}


def zone(user: dict) -> ZoneInfo:
    try:
        return ZoneInfo(user.get("timezone") or "UTC")
    except (ValueError, KeyError):
        return ZoneInfo("UTC")


def now_for(user: dict) -> datetime:
    return datetime.now(zone(user))


def to_stored(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(STORED)


def from_stored(text: str) -> datetime:
    return datetime.strptime(text, STORED).replace(tzinfo=UTC)


def describe(moment: datetime, user: dict) -> str:
    """e.g. 'Tue 8 Dec, 17:00'."""
    local = moment.astimezone(zone(user))
    return f"{local:%a} {local.day} {local:%b}, {local:%H:%M}"


def next_run(due: datetime, repeat: str, user: dict, after: datetime) -> datetime:
    """The first run of a repeating task later than `after`, at the same local time of day."""
    tz = zone(user)
    local = due.astimezone(tz).replace(tzinfo=None)  # wall-clock time
    step = timedelta(days=7 if repeat == "weekly" else 1)
    while True:
        local += step
        if repeat == "weekdays" and local.weekday() >= 5:
            continue
        moment = local.replace(tzinfo=tz)
        if moment > after:
            return moment


async def schedule_task(user: dict, task: str, time: str, repeat: str = "") -> str:
    task, repeat = task.strip(), (repeat or "").strip().lower()
    if repeat in ("none", "once", "no"):
        repeat = ""
    if repeat not in REPEATS:
        return "Error: repeat must be one of daily, weekdays, weekly, or empty for once."
    try:
        local = datetime.fromisoformat(time.strip().replace(" ", "T"))
    except ValueError:
        return "Error: give the time as YYYY-MM-DD HH:MM, in the user's timezone."
    moment = local.replace(tzinfo=zone(user)) if local.tzinfo is None else local
    now = now_for(user)
    if moment < now - timedelta(minutes=1):
        return f"Error: that time has passed. It's now {describe(now, user)}."
    with get_db() as db:
        count = db.execute("SELECT COUNT(*) FROM tasks WHERE user_id = ?", (user["id"],)).fetchone()[0]
        if count >= MAX_TASKS:
            return "Error: the user has too many scheduled tasks. Ask them to cancel some first."
        task_id = db.execute(
            "INSERT INTO tasks (user_id, task, run_at, repeat) VALUES (?, ?, ?, ?) RETURNING id",
            (user["id"], task, to_stored(moment), repeat),
        ).fetchone()["id"]
    when = describe(moment, user) + ("" if not repeat else f", then {REPEATS[repeat]}")
    return f"Scheduled (task {task_id}) for {when}. At that time it runs in a new chat."


def user_tasks(user: dict) -> list[dict]:
    with get_db() as db:
        rows = db.execute(
            "SELECT id, task, run_at, repeat FROM tasks WHERE user_id = ? ORDER BY run_at", (user["id"],)
        ).fetchall()
    return [
        {"id": r["id"], "task": r["task"], "when": describe(from_stored(r["run_at"]), user),
         "repeat": REPEATS[r["repeat"]]}
        for r in rows
    ]


async def list_tasks(user: dict) -> str:
    tasks = user_tasks(user)
    if not tasks:
        return "No scheduled tasks."
    return "\n".join(f"- {t['id']}: {t['task']} ({t['when']}, {t['repeat']})" for t in tasks)


def cancel(user: dict, task_id: int) -> bool:
    with get_db() as db:
        return db.execute("DELETE FROM tasks WHERE id = ? AND user_id = ?", (task_id, user["id"])).rowcount > 0


async def cancel_task(user: dict, id: int) -> str:
    return "Cancelled." if cancel(user, id) else "No scheduled task with that id."


TOOLS = [
    Tool(
        name="schedule_task",
        description=(
            "Do something later, at a set time: a reminder, or a task to run then (e.g. check the "
            "weather every morning). At that time you get the task again in a new chat and do it."
        ),
        parameters={
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "What to do then, as an instruction, e.g. 'Remind the user to call mom'",
                },
                "time": {"type": "string", "description": "When, in the user's timezone: YYYY-MM-DD HH:MM"},
                "repeat": {
                    "type": "string",
                    "enum": ["", "daily", "weekdays", "weekly"],
                    "description": "Empty for once",
                },
            },
            "required": ["task", "time"],
        },
        run=schedule_task,
        label=lambda args: f"Scheduling: {args.get('task', '')}"[:80],
    ),
    Tool(
        name="list_tasks",
        description="List the user's scheduled tasks and reminders, with their ids.",
        parameters={"type": "object", "properties": {}},
        run=list_tasks,
        label=lambda args: "Checking scheduled tasks",
    ),
    Tool(
        name="cancel_task",
        description="Cancel a scheduled task or reminder, by its id from list_tasks.",
        parameters={"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
        run=cancel_task,
        label=lambda args: "Cancelling a scheduled task",
    ),
]
