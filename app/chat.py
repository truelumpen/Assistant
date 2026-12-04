"""Chat API: list, create and delete chats, and send a message with a streamed reply."""

import json
import logging
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app import agent, approvals, llm
from app.auth import current_user
from app.db import get_db
from app.tools.memory import recall

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

# Only the most recent messages are sent to the model, so long chats still fit its context.
HISTORY_LIMIT = 40


def system_prompt(user: dict) -> str:
    prompt = (
        "You are Assistant, a helpful personal AI assistant. "
        "Be concise and friendly. Use Markdown when it helps readability. "
        f"You are talking to {user['name']}. Today is {date.today():%A, %d %B %Y}.\n\n"
        "Use your tools when they help: search the web for anything current or uncertain "
        "and cite the links you used. When the user shares a lasting fact about "
        "themselves, save it with `remember`."
    )
    if facts := recall(user["id"]):
        prompt += "\n\nWhat you remember about the user (id: fact):\n"
        prompt += "\n".join(f"- {m['id']}: {m['fact']}" for m in facts)
    return prompt


def owned_chat(db, chat_id: int, user: dict):
    """The chat if it belongs to this user. Anyone else's chat looks the same as a missing one."""
    chat = db.execute(
        "SELECT * FROM chats WHERE id = ? AND user_id = ?", (chat_id, user["id"])
    ).fetchone()
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return chat


@router.get("/me")
def me(user: dict = Depends(current_user)):
    return user


class UserSettings(BaseModel):
    full_access: bool


@router.put("/settings")
def update_settings(body: UserSettings, user: dict = Depends(current_user)):
    with get_db() as db:
        db.execute("UPDATE users SET full_access = ? WHERE id = ?", (body.full_access, user["id"]))
    return body


@router.get("/memories")
def list_memories(user: dict = Depends(current_user)):
    return recall(user["id"])


@router.delete("/memories/{memory_id}")
def delete_memory(memory_id: int, user: dict = Depends(current_user)):
    with get_db() as db:
        db.execute("DELETE FROM memories WHERE id = ? AND user_id = ?", (memory_id, user["id"]))
    return {"ok": True}


class Decision(BaseModel):
    approved: bool


@router.post("/approvals/{approval_id}")
def decide(approval_id: str, body: Decision, user: dict = Depends(current_user)):
    if not approvals.answer(user["id"], approval_id, body.approved):
        raise HTTPException(status_code=404, detail="Nothing waiting for approval")
    return {"ok": True}


@router.get("/chats")
def list_chats(user: dict = Depends(current_user)):
    with get_db() as db:
        rows = db.execute(
            "SELECT id, title FROM chats WHERE user_id = ? ORDER BY updated_at DESC, id DESC",
            (user["id"],),
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/chats")
def create_chat(user: dict = Depends(current_user)):
    with get_db() as db:
        chat_id = db.execute(
            "INSERT INTO chats (user_id) VALUES (?) RETURNING id", (user["id"],)
        ).fetchone()["id"]
    return {"id": chat_id, "title": None}


@router.delete("/chats/{chat_id}")
def delete_chat(chat_id: int, user: dict = Depends(current_user)):
    with get_db() as db:
        owned_chat(db, chat_id, user)
        db.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
    return {"ok": True}


@router.get("/chats/{chat_id}/messages")
def list_messages(chat_id: int, user: dict = Depends(current_user)):
    with get_db() as db:
        owned_chat(db, chat_id, user)
        rows = db.execute(
            "SELECT role, content, steps FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,)
        ).fetchall()
    return [{**r, "steps": json.loads(r["steps"] or "[]")} for r in rows]


class NewMessage(BaseModel):
    content: str = Field(min_length=1, max_length=20_000)


def sse(event: dict) -> str:
    """One Server-Sent Event: the browser reads these off the response as they arrive."""
    return f"data: {json.dumps(event)}\n\n"


@router.post("/chats/{chat_id}/messages")
async def send_message(chat_id: int, body: NewMessage, user: dict = Depends(current_user)):
    # Refuse before saving anything, so a busy GPU leaves no half-finished turn behind.
    if llm.gate.is_full():
        raise HTTPException(status_code=503, detail="High usage right now. Try again in a minute.")

    with get_db() as db:
        chat = owned_chat(db, chat_id, user)
        db.execute(
            "INSERT INTO messages (chat_id, role, content) VALUES (?, 'user', ?)",
            (chat_id, body.content),
        )
        title = chat["title"] or body.content[:60]
        db.execute(
            "UPDATE chats SET title = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (title, chat_id),
        )
        recent = db.execute(
            "SELECT role, content FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
            (chat_id, HISTORY_LIMIT),
        ).fetchall()

    history = [{"role": "system", "content": system_prompt(user)}]
    history += [dict(r) for r in reversed(recent)]

    async def events():
        reply, steps = "", []
        try:
            async for event in agent.run_turn(user, history):
                if event["type"] == "token":
                    reply += event["text"]
                elif event["type"] == "tool_start":
                    steps.append({"label": event["label"], "status": "running"})
                elif event["type"] == "tool_end":
                    steps[-1]["status"] = event["status"]
                yield sse(event)
            yield sse({"type": "done", "title": title})
        except Exception:
            log.exception("Reply failed for chat %s", chat_id)
            yield sse({"type": "error", "message": "The model is unreachable right now."})
        finally:
            # Runs even if the user closes the tab mid-reply: keep what was generated.
            if reply or steps:
                with get_db() as db:
                    db.execute(
                        "INSERT INTO messages (chat_id, role, content, steps) "
                        "VALUES (?, 'assistant', ?, ?)",
                        (chat_id, reply, json.dumps(steps) if steps else None),
                    )

    return StreamingResponse(events(), media_type="text/event-stream")
