"""Scheduled tasks: the assistant saves a task with a time, and app/scheduler.py
runs it then, in the chat it was asked in, as if the user had just asked.

Times are written and shown in the user's timezone (their browser reports it)
and stored in UTC. A repeating task keeps its wall-clock time across daylight
saving changes: "daily at 9:00" stays 9:00.
"""

import re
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


NOT_DONE = "Not scheduled (don't tell the user it is; fix the call and try again): "
REPEAT_WORDS = {
    "": "", "none": "", "once": "", "no": "",
    "daily": "daily", "every day": "daily", "everyday": "daily",
    "weekdays": "weekdays", "weekday": "weekdays", "every weekday": "weekdays",
    "weekly": "weekly", "every week": "weekly",
}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


# What the user's own words say about repeating. qwen often leaves `repeat` out:
# "three times a day at 10, 14 and 18" became three one-off tasks, and it then told
# the user they would repeat. So when it does, the code reads the request itself.
SAYS_REPEAT = [
    ("weekdays", re.compile(r"\bweekdays?\b|\bwork ?days?\b|monday (to|through|-) ?friday|mon ?- ?fri", re.I)),
    ("weekly", re.compile(r"\b(every|each) (week|(mon|tues|wednes|thurs|fri|satur|sun)day)\b|\bweekly\b", re.I)),
    ("daily", re.compile(
        r"\b(every|each) (day|morning|afternoon|evening|night)\b|\beveryday\b|\bdaily\b|"
        r"\btimes? (a|per) day\b|\bevery \d+ hours\b", re.I)),
]


def says_repeat(request: str) -> str:
    return next((repeat for repeat, words in SAYS_REPEAT if words.search(request or "")), "")


def split_times(time: str) -> list[str]:
    """'10:00, 14:00 and 18:00' -> three times. A full date-time stays whole."""
    if "T" in time or "-" in time:
        return [time]
    return [t for t in re.split(r"\s*(?:,|;|&|\band\b)\s*", time) if t.strip()]


def same_slot(moment: datetime, other: datetime, repeat: str, user: dict) -> bool:
    """Whether two runs of a task are the same schedule: for a daily task, the
    same time of day; for a weekly one, also the same weekday."""
    a, b = moment.astimezone(zone(user)), other.astimezone(zone(user))
    if not repeat:
        return a == b
    if repeat == "weekly":
        return (a.weekday(), a.time()) == (b.weekday(), b.time())
    return a.time() == b.time()


def parse_clock(text: str) -> tuple[int, int]:
    """'17:00', '5 pm', '5:30pm', '9' -> (hour, minute)."""
    text = text.strip().lower().replace(".", "")
    pm, am = text.endswith("pm"), text.endswith("am")
    text = text.removesuffix("pm").removesuffix("am").strip()
    hour, _, minute = text.partition(":")
    hour, minute = int(hour), int(minute or 0)
    if pm and hour < 12:
        hour += 12
    if am and hour == 12:
        hour = 0
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(text)
    return hour, minute


def resolve(user: dict, day: str, time: str, in_minutes: int | None, repeat: str) -> datetime:
    """Turns what the model says ("tomorrow", "17:00") into the moment to run.
    Date arithmetic stays here: small models get "tomorrow" wrong."""
    now = now_for(user)
    if in_minutes:
        return now + timedelta(minutes=int(in_minutes))
    if "T" in time or len(time) > 8:  # a full date and time
        moment = datetime.fromisoformat(time.strip().replace(" ", "T").replace("Z", "+00:00"))
        # An offset the model gave counts; without one it's the user's own clock.
        return moment.astimezone(zone(user)) if moment.tzinfo else moment.replace(tzinfo=zone(user))
    hour, minute = parse_clock(time)
    day = (day or "today").strip().lower()
    today = now.date()
    if day == "today":
        date = today
    elif day == "tomorrow":
        date = today + timedelta(days=1)
    elif day in WEEKDAYS:
        date = today + timedelta(days=(WEEKDAYS.index(day) - today.weekday()) % 7)
    else:
        date = datetime.fromisoformat(day).date()
    moment = datetime(date.year, date.month, date.day, hour, minute, tzinfo=zone(user))
    if day in WEEKDAYS and moment <= now:
        moment += timedelta(days=7)  # "friday" said on a Friday evening: next week's
    if repeat and (moment <= now or (repeat == "weekdays" and moment.weekday() >= 5)):
        moment = next_run(moment, repeat, user, max(now, moment))  # the first run still to come
    return moment


async def schedule_task(
    user: dict, task: str, time: str = "", day: str = "today", repeat: str = "", in_minutes: int | None = None
) -> str:
    task, day = task.strip(), (day or "today").strip().lower()
    repeat = REPEAT_WORDS.get((repeat or "").strip().lower(), "?")
    # Models often put the repeat in the day: "weekdays", "every monday".
    if day in REPEAT_WORDS:
        day, repeat = "today", repeat or REPEAT_WORDS[day]
    elif day.removeprefix("every ") in WEEKDAYS:
        day, repeat = day.removeprefix("every "), repeat or ("weekly" if day.startswith("every ") else "")
    if repeat == "" and not in_minutes:
        repeat = says_repeat(user.get("request", ""))  # see SAYS_REPEAT
    if repeat not in REPEATS:
        return NOT_DONE + "repeat must be daily, weekdays, weekly, or empty for once."
    if not time and not in_minutes:
        return NOT_DONE + "give a time (HH:MM) or in_minutes."
    return "\n".join(_schedule_one(user, task, day, t, in_minutes, repeat) for t in split_times(time) or [""])


def _schedule_one(user: dict, task: str, day: str, time: str, in_minutes: int | None, repeat: str) -> str:
    try:
        moment = resolve(user, day, time, in_minutes, repeat)
    except (ValueError, TypeError):
        return NOT_DONE + "give day as today, tomorrow, a weekday or YYYY-MM-DD, and time as HH:MM."
    now = now_for(user)
    if moment < now - timedelta(minutes=1):
        return NOT_DONE + f"{time} has passed. It's now {describe(now, user)}."
    with get_db() as db:
        mine = db.execute("SELECT id, task, run_at, repeat FROM tasks WHERE user_id = ?", (user["id"],)).fetchall()
        for t in mine:
            if t["task"] == task and t["repeat"] == repeat and same_slot(from_stored(t["run_at"]), moment, repeat, user):
                return f"Already scheduled (task {t['id']}): {describe(moment, user)}{then(repeat)}."
        if len(mine) >= MAX_TASKS:
            return NOT_DONE + "the user has too many scheduled tasks. Ask them to cancel some first."
        task_id = db.execute(
            "INSERT INTO tasks (user_id, task, run_at, repeat, chat_id) VALUES (?, ?, ?, ?, ?) RETURNING id",
            (user["id"], task, to_stored(moment), repeat, user.get("chat_id")),
        ).fetchone()["id"]
    return f"Scheduled (task {task_id}) for {describe(moment, user)}{then(repeat)}. Tell the user this."


def then(repeat: str) -> str:
    # Said either way: told nothing, the model claimed one-off tasks would repeat.
    return f", then {REPEATS[repeat]}" if repeat else ", once only (it does not repeat)"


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
            "weather every morning). At that time you get the task again in this chat and do it. "
            "For something that repeats, set repeat; several times a day: give them all in time."
        ),
        parameters={
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "What to do then, as an instruction, e.g. 'Remind the user to call mom'",
                },
                "day": {
                    "type": "string",
                    "description": "today, tomorrow, a weekday (e.g. friday) or YYYY-MM-DD. Default today",
                },
                "time": {
                    "type": "string",
                    "description": "Time of day, 24-hour HH:MM, e.g. 17:00; several: 10:00, 14:00, 18:00",
                },
                "in_minutes": {
                    "type": "integer",
                    "description": "Instead of day and time, for 'in 20 minutes' or 'in 2 hours' (120)",
                },
                "repeat": {
                    "type": "string",
                    "enum": ["", "daily", "weekdays", "weekly"],
                    "description": "daily also for 'every morning' or 'three times a day'. Empty for once",
                },
            },
            "required": ["task"],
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
