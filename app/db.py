"""SQLite storage: users, their chats and messages, and what the assistant remembers."""

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.config import settings

SCHEMA = """
-- Ids of deleted accounts, never handed out again: sessions are signed cookies
-- holding only the id, so a reused id would let an old login open the new account.
CREATE TABLE IF NOT EXISTS retired_users (
    id             INTEGER PRIMARY KEY,
    -- 0 while the account's cloud computer (its saved logins and files) still
    -- waits to be erased: the scheduler keeps trying until the manager confirms.
    computer_wiped INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY,
    google_sub TEXT UNIQUE NOT NULL,   -- Google's permanent id for the account
    email      TEXT NOT NULL,
    name       TEXT NOT NULL,
    picture    TEXT,
    -- 0: ask before risky actions, 1: run them without asking (what a new account starts with)
    full_access INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS chats (
    -- AUTOINCREMENT: a deleted chat's id is never given to a new chat. A reply still
    -- being written when its chat is deleted must find no chat, not someone else's.
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title      TEXT,                   -- set from the first message
    -- 1 once text from outside (a file, a web page, a tool's result) has been in the
    -- chat: from then on, sending data out needs the user's OK (see app/agent.py).
    outside_text INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY,
    chat_id    INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content    TEXT NOT NULL,
    steps      TEXT,                   -- JSON list of tool steps shown above a reply
    trace      TEXT,                   -- JSON: the reply's tool calls and short results, for the model
    attachments TEXT,                  -- JSON list of upload ids
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS memories (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    fact       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS uploads (
    id         TEXT PRIMARY KEY,       -- random, also the file name on disk
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,          -- the original file name
    kind       TEXT NOT NULL CHECK (kind IN ('image', 'document')),
    mime       TEXT NOT NULL,
    text       TEXT,                   -- extracted text, for documents
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Per-user plugin state. No row means the plugin's default (on or off).
CREATE TABLE IF NOT EXISTS user_plugins (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    plugin_id   TEXT NOT NULL,
    enabled     INTEGER NOT NULL,
    credentials TEXT,                  -- encrypted JSON (tokens), NULL if not connected
    PRIMARY KEY (user_id, plugin_id)
);

-- MCP servers a user added by URL ("custom connectors").
CREATE TABLE IF NOT EXISTS connectors (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    url         TEXT NOT NULL,
    credentials TEXT,                  -- encrypted bearer token, if the server needs one
    tools       TEXT NOT NULL,         -- JSON list of the tools it offered when added
    enabled     INTEGER NOT NULL DEFAULT 1
);

-- Tasks the assistant runs later on its own: reminders and repeating jobs.
CREATE TABLE IF NOT EXISTS tasks (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    task       TEXT NOT NULL,          -- what to do, in the user's words
    run_at     TEXT NOT NULL,          -- next run, UTC "YYYY-MM-DD HH:MM:SS"
    repeat     TEXT NOT NULL DEFAULT '' CHECK (repeat IN ('', 'daily', 'weekdays', 'weekly')),
    chat_id    INTEGER,                -- where it was asked for, and where its replies go
    started_at TEXT,                   -- set while it runs; still set after a restart: it was interrupted
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS tasks_by_time ON tasks(run_at);
CREATE INDEX IF NOT EXISTS chats_by_user ON chats(user_id, updated_at);
CREATE INDEX IF NOT EXISTS messages_by_chat ON messages(chat_id, id);
"""


def init_db() -> None:
    Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
    with get_db() as db:
        db.executescript(SCHEMA)
        # Columns added after the first release: CREATE TABLE IF NOT EXISTS skips existing tables.
        added = {
            "messages": ["trace TEXT"],
            "users": ["default_prompt TEXT NOT NULL DEFAULT ''", "timezone TEXT NOT NULL DEFAULT 'UTC'",
                      # 0: fast responses, 1: the model reasons before each step
                      "reasoning INTEGER NOT NULL DEFAULT 0"],
            "tasks": ["chat_id INTEGER", "started_at TEXT"],
            "chats": ["outside_text INTEGER NOT NULL DEFAULT 0"],
            "retired_users": ["computer_wiped INTEGER NOT NULL DEFAULT 1"],
        }
        for table, wanted in added.items():
            columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
            for column in wanted:
                if column.split()[0] not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
    keep_chat_ids()


def keep_chat_ids() -> None:
    """Databases from before chats had AUTOINCREMENT: rebuilds the table with it,
    keeping every chat and its id. SQLite can't add it to an existing column."""
    conn = sqlite3.connect(settings.db_path, isolation_level=None)  # we say BEGIN and COMMIT ourselves
    try:
        made = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'chats'").fetchone()[0]
        if "PRIMARY KEY AUTOINCREMENT" in made.upper():
            return
        # Off for the swap: with it on, dropping the old table would delete every message.
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Built beside the old one, then renamed into its place: the messages'
            # reference to "chats" is by name, and so ends up on the new table.
            create = re.search(r"CREATE TABLE IF NOT EXISTS chats \(.*?\n\);", SCHEMA, re.DOTALL).group()
            conn.execute(create.replace("IF NOT EXISTS chats", "chats_new"))
            conn.execute(
                "INSERT INTO chats_new (id, user_id, title, outside_text, created_at, updated_at) "
                "SELECT id, user_id, title, outside_text, created_at, updated_at FROM chats"
            )
            conn.execute("DROP TABLE chats")
            conn.execute("ALTER TABLE chats_new RENAME TO chats")
            conn.execute("CREATE INDEX IF NOT EXISTS chats_by_user ON chats(user_id, updated_at)")
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("The chats table could not be rebuilt without breaking its messages.")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    """A connection that commits on success, rolls back on error, and always closes."""
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row  # rows behave like dicts: row["email"]
    conn.execute("PRAGMA foreign_keys = ON")  # makes ON DELETE CASCADE work
    conn.execute("PRAGMA secure_delete = ON")  # deleted rows are overwritten, not left in free pages
    try:
        with conn:
            yield conn
    finally:
        conn.close()
