"""Long-term memory: short facts about the user, kept across chats.

Every saved fact is put into the system prompt of each new reply (see
chat.system_prompt), so the model simply knows them. MAX_FACTS keeps that small.
"""

from app.db import get_db
from app.tools.base import Tool

MAX_FACTS = 100
MAX_FACT_CHARS = 300
# All facts together: at 100 facts of 300 characters the system prompt alone would
# take 10,000 of the model's 12,000-token budget (see agent.CONTEXT_BUDGET).
MAX_TOTAL_CHARS = 6_000


def recall(user_id: int) -> list[dict]:
    with get_db() as db:
        rows = db.execute(
            "SELECT id, fact FROM memories WHERE user_id = ? ORDER BY id", (user_id,)
        ).fetchall()
    return [dict(r) for r in rows]


async def remember(user: dict, fact: str) -> str:
    fact = fact.strip()
    if len(fact) > MAX_FACT_CHARS:  # every fact goes into every system prompt
        return f"Not saved: keep a fact under {MAX_FACT_CHARS} characters."
    with get_db() as db:
        count, chars = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(fact)), 0) FROM memories WHERE user_id = ?", (user["id"],)
        ).fetchone()
        if count >= MAX_FACTS or chars + len(fact) > MAX_TOTAL_CHARS:
            return "Memory is full. Ask the user which facts to forget first."
        db.execute("INSERT INTO memories (user_id, fact) VALUES (?, ?)", (user["id"], fact))
    return "Saved."


async def forget(user: dict, id: int) -> str:
    with get_db() as db:
        deleted = db.execute(
            "DELETE FROM memories WHERE id = ? AND user_id = ?", (id, user["id"])
        ).rowcount
    return "Forgotten." if deleted else "No memory with that id."


TOOLS = [
    Tool(
        name="remember",
        description=(
            "Save a lasting fact about the user for future chats: preferences, plans, "
            "people, details they share. One short fact per call. "
            "Don't save things only relevant to this chat."
        ),
        parameters={
            "type": "object",
            "properties": {
                "fact": {"type": "string", "description": "e.g. 'Prefers replies in Spanish'"}
            },
            "required": ["fact"],
        },
        run=remember,
        label=lambda args: "Saving to memory",
    ),
    Tool(
        name="forget",
        description="Delete a saved fact about the user, by its id from the memory list.",
        parameters={
            "type": "object",
            "properties": {"id": {"type": "integer"}},
            "required": ["id"],
        },
        run=forget,
        label=lambda args: "Removing from memory",
    ),
]
