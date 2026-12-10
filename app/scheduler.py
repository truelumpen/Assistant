"""Runs scheduled tasks when they're due.

A loop in the web app checks every CHECK_EVERY seconds and takes due tasks one
at a time. A task is marked as started just before it runs, and taken off the
schedule (or moved to its next time, if it repeats) when it has run. So a task
that fails, or a restart in the middle, costs nothing but that one run: the
tasks behind it are still there.

A task found already marked when the app starts was cut off by a restart. It is
not run again: it may have got as far as acting, and doing that twice is worse
than once. Instead the user is told, in the task's chat, that it was interrupted.

A task runs like a message from the user, in the chat it was asked in (with that
chat's history, so it knows what came before; a new chat if that one is gone),
with no one there to approve actions (see agent.run_tool). The reply also goes
to Telegram if the user connected it.

The server is off at night: tasks that came due meanwhile run as soon as it
starts again, and the assistant is told how late it is.
"""

import asyncio
import logging
import sqlite3
from datetime import UTC, datetime, timedelta

from app import agent, llm
from app.auth import load_user
from app.chat import (
    HISTORY_LIMIT, SCHEDULED, default_prompt_exchange, files_in, record, save_reply, system_prompt,
    to_model_messages, wipe_pending,
)
from app.db import get_db
from app.plugins import store, telegram
from app.plugins.registry import PLUGINS, is_enabled, status
from app.tools.tasks import describe, from_stored, next_run, to_stored
from app.uploads import upload_dir

log = logging.getLogger(__name__)
CHECK_EVERY = 30  # seconds
LATE = timedelta(minutes=10)  # later than this, the assistant mentions it
SWEEP_EVERY = 3600  # seconds between sweeps for uploads nobody uses
UNUSED_AFTER = timedelta(hours=24)  # a file picked but still not sent by then never will be


def claim_next(now: datetime) -> dict | None:
    """The task that has been due longest, marked as started; None if nothing is due."""
    with get_db() as db:
        row = db.execute(
            "UPDATE tasks SET started_at = ? WHERE id = (SELECT id FROM tasks WHERE run_at <= ? "
            "AND started_at IS NULL ORDER BY run_at, id LIMIT 1) RETURNING *",
            (to_stored(now), to_stored(now)),
        ).fetchone()
    return dict(row) if row else None


def finish(row: dict, now: datetime) -> None:
    """Takes a task that has run off the schedule, or moves it to its next time."""
    with get_db() as db:
        if row["repeat"]:
            user = {"timezone": user_timezone(db, row["user_id"])}
            later = next_run(from_stored(row["run_at"]), row["repeat"], user, now)
            db.execute("UPDATE tasks SET run_at = ?, started_at = NULL WHERE id = ?", (to_stored(later), row["id"]))
        else:
            db.execute("DELETE FROM tasks WHERE id = ?", (row["id"],))


INTERRUPTED = (
    "This didn't finish: the server stopped or failed while it was running. It wasn't run again, "
    "in case part of it was already done. Ask me if you still need it."
)


def tell_interrupted(row: dict) -> None:
    """Says in the task's chat that its run was cut off."""
    user = load_user(row["user_id"])
    if user is not None:
        post(user, row.get("chat_id"), f"{SCHEDULED} {row['task']}", row["task"], INTERRUPTED, [], [])


def recover_interrupted(now: datetime | None = None) -> int:
    """Called when the app starts: nothing is running yet, so every task still
    marked as started was cut off by the restart. Returns how many there were."""
    now = now or datetime.now(UTC)
    with get_db() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM tasks WHERE started_at IS NOT NULL ORDER BY run_at, id")]
    for row in rows:
        tell_interrupted(row)
        finish(row, now)
    return len(rows)


def user_timezone(db, user_id: int) -> str:
    row = db.execute("SELECT timezone FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["timezone"] if row else "UTC"


def earlier_messages(user: dict, chat_id: int | None) -> tuple[list[dict], bool] | None:
    """The chat a task was asked in, for the model as send_message gives it, and
    whether outside text has been in it; None if there's no such chat any more."""
    if not chat_id:
        return None
    with get_db() as db:
        chat = db.execute("SELECT outside_text FROM chats WHERE id = ? AND user_id = ?", (chat_id, user["id"])).fetchone()
        if chat is None:
            return None
        recent = db.execute(
            "SELECT * FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?", (chat_id, HISTORY_LIMIT - 1)
        ).fetchall()
    return [m for row in reversed(recent) for m in to_model_messages(user, row, latest=False)], bool(chat["outside_text"])


async def run_task(row: dict, now: datetime) -> int | None:
    """Runs one task in the chat it was asked in. Returns the chat's id."""
    user = load_user(row["user_id"])
    if user is None:
        return None
    due = from_stored(row["run_at"])
    message = f"{SCHEDULED} {row['task']}"
    if now - due > LATE:
        message += f"\n(It was due {describe(due, user)}; the server was off, so it runs late.)"
    # The model also gets a nudge the chat doesn't show: small models otherwise chat on.
    nudge = "\nDo it now. If it's a reminder, reply with only the reminder, in one short sentence."
    earlier, tainted = earlier_messages(user, row.get("chat_id")) or (None, False)
    history = [
        {"role": "system", "content": system_prompt(user)},
        *default_prompt_exchange(user),
        *(earlier or []),
        {"role": "user", "content": message + nudge},
    ]
    reply, steps = "", []
    chat_id = row.get("chat_id") if earlier is not None else None
    try:
        asked = {**user, "chat_id": chat_id, "request": ""}
        async for event in agent.run_turn(asked, history, unattended=True, tainted=tainted):
            reply += record(user, event, steps)
    except Exception:
        log.exception("Scheduled task %s failed", row["id"])
        reply = reply or "I couldn't do this scheduled task: the model was unreachable."
    # The messages appear only now, finished, so the page's notice shows the answer.
    chat_id = post(user, chat_id, message, row["task"], reply, steps, agent.this_turn(history))
    if chat_id is not None:
        await tell_on_telegram(user, reply)
    return chat_id


def post(user: dict, chat_id: int | None, message: str, task: str, reply: str, steps: list[dict],
         turn: list[dict]) -> int | None:
    """Writes a task's message and its reply into the user's chat, all or nothing.
    The run took a while: the chat may be gone by now (then a new one is made),
    or the whole account (then nothing is written, and None returned)."""
    try:
        with get_db() as db:
            # The owner is part of the statement: this only ever touches the user's own chat.
            still_there = chat_id is not None and db.execute(
                "UPDATE chats SET updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?", (chat_id, user["id"])
            ).rowcount
            if not still_there:
                chat_id = db.execute(
                    "INSERT INTO chats (user_id, title) VALUES (?, ?) RETURNING id",
                    (user["id"], f"⏰ {task}"[:60]),
                ).fetchone()["id"]
            db.execute("INSERT INTO messages (chat_id, role, content) VALUES (?, 'user', ?)", (chat_id, message))
            save_reply(chat_id, user["id"], reply, steps, turn, db=db)
    except sqlite3.IntegrityError:
        return None  # no such user any more
    return chat_id


async def tell_on_telegram(user: dict, reply: str) -> None:
    """Sends the reply to Telegram too, if the user connected it and has it switched on."""
    plugin = PLUGINS["telegram"]
    saved = store.states(user["id"]).get("telegram")
    if not (status(plugin, user, saved) == "ready" and is_enabled(plugin, saved) and reply.strip()):
        return
    creds = store.credentials(user["id"], "telegram")
    if creds:
        try:
            await telegram.send(creds["chat_id"], reply[:4000])
        except Exception:
            log.exception("Couldn't send a scheduled reply to Telegram")


async def run_due(now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    while True:  # one at a time: there's one GPU anyway
        try:
            # A task takes a place like any reply. With none free it stays on the
            # schedule, untouched, for the next round.
            llm.gate.enter()
        except llm.Busy:
            return
        try:
            row = claim_next(now)
            if row is None:
                return
            try:
                await run_task(row, now)
            except Exception:
                # Only this run is lost. Without this, the tasks behind it would wait
                # for the next round, and this one would stay "started" until a restart.
                log.exception("Scheduled task %s could not be run", row["id"])
                tell_interrupted(row)
            finish(row, now)
        finally:
            llm.gate.leave()


def sweep_uploads(now: datetime | None = None) -> int:
    """Deletes uploads no message uses. A file is stored the moment it's picked,
    before the message is sent; if the message never is (the tab was closed, the
    file removed again), nothing else would ever delete it. Returns how many went."""
    before = to_stored((now or datetime.now(UTC)) - UNUSED_AFTER)  # created_at is UTC in the same format
    with get_db() as db:
        used = files_in(db.execute(
            "SELECT attachments, steps FROM messages WHERE attachments IS NOT NULL OR steps IS NOT NULL"
        ).fetchall())
        old = [r["id"] for r in db.execute("SELECT id FROM uploads WHERE created_at < ?", (before,))]
        unused = [i for i in old if i not in used]
        db.executemany("DELETE FROM uploads WHERE id = ?", [(i,) for i in unused])
        known = {r["id"] for r in db.execute("SELECT id FROM uploads")}
    for upload_id in unused:
        (upload_dir() / upload_id).unlink(missing_ok=True)
    # Files with no row at all: left by a crash between writing the file and saving its row.
    strays = 0
    if upload_dir().is_dir():
        for path in upload_dir().iterdir():
            if path.name not in known and path.stat().st_mtime < (now or datetime.now(UTC)).timestamp() - 3600:
                path.unlink(missing_ok=True)
                strays += 1
    return len(unused) + strays


async def run_forever() -> None:
    last_sweep = 0.0
    try:
        if cut_off := recover_interrupted():
            log.warning("%s scheduled tasks were interrupted by the last restart", cut_off)
    except Exception:
        log.exception("Could not look for interrupted tasks")
    while True:
        try:
            await run_due()
            if asyncio.get_running_loop().time() - last_sweep >= SWEEP_EVERY:
                last_sweep = asyncio.get_running_loop().time()
                if swept := await asyncio.to_thread(sweep_uploads):
                    log.info("Removed %s unused uploads", swept)
                if left := await wipe_pending():
                    log.warning("%s deleted accounts still have a cloud computer to erase", left)
        except Exception:
            log.exception("Scheduler round failed")
        await asyncio.sleep(CHECK_EVERY)
