"""The agent loop: let the model answer, run the tools it asks for, repeat.

One user message can take several rounds: the model searches, reads the
results, maybe opens a page, then writes its answer. Each round is one call
to the model; tool results are fed back in as "tool" messages.
"""

import logging
from collections.abc import AsyncIterator

from app import approvals, llm
from app.plugins.registry import tools_for
from app.tools.base import Seen, Shown, Tool

log = logging.getLogger(__name__)

ATTEMPTS = 3  # tries per round when the model garbles a tool call
RETRY_NOTE = (
    "(Note from the app, not the user: your last tool call was malformed XML, so it did not run. "
    "Make the call again, closing each parameter exactly once. Don't repeat what you already said.)"
)
MAX_ROUNDS = 12  # browsing takes many small steps; this still stops a model looping forever


async def run_turn(user: dict, messages: list[dict], unattended: bool = False) -> AsyncIterator[dict]:
    """Yields events for the browser: queued, token, tool_start, approval, tool_end.
    Unattended turns (scheduled tasks) have no one to approve risky actions."""
    tools = tools_for(user)  # only the plugins this user has switched on
    schemas = [tool.schema() for tool in tools.values()]

    said_something = False  # text from an earlier round gets a paragraph break before the next
    for _ in range(MAX_ROUNDS):
        for attempt in range(1, ATTEMPTS + 1):
            text, calls = "", []
            if llm.gate.must_wait():
                yield {"type": "queued"}
            keep_latest_images(messages)
            try:
                # The GPU slot is held only while the model generates, never while a tool
                # runs or an approval waits, so one slow user can't block everyone else.
                async with llm.gate.slot():
                    async for kind, value in llm.stream_chat(messages, schemas):
                        if kind == "text":
                            if not text and said_something:
                                yield {"type": "token", "text": "\n\n"}
                            text += value
                            yield {"type": "token", "text": value}
                        else:
                            calls.append(value)
                break
            except llm.ModelOutputError as exc:
                # A garbled tool call. Ask again; if words already reached the user,
                # keep them and tell the model its call didn't run, so it neither
                # repeats itself nor believes the action happened.
                if attempt == ATTEMPTS:
                    raise
                log.warning("Retrying a round after bad model output: %s", exc)
                if text:
                    said_something = True
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": RETRY_NOTE})
                elif messages[-1].get("content") != RETRY_NOTE:
                    # Nothing said yet. The same prompt gives the same broken call
                    # (qwen adds a stray </parameter>), so it needs the note too.
                    messages.append({"role": "user", "content": RETRY_NOTE})

        said_something = said_something or bool(text)
        # Ollama wants each call wrapped as {"function": {...}}. Without the wrapper
        # it shows the model its own earlier calls with no name, and the model
        # copies that: a call with an empty name, which Ollama can't parse.
        messages.append({"role": "assistant", "content": text, "tool_calls": [{"function": c} for c in calls]})
        if not calls:
            return

        for call in calls:
            name, args = call["name"], call.get("arguments") or {}
            result = {}
            async for event in run_tool(user, tools.get(name), name, args, unattended):
                if event["type"] == "result":
                    result = event
                else:
                    yield event
            message = {"role": "tool", "tool_name": name, "content": result["text"]}
            if result.get("images"):
                message["images"] = result["images"]
            messages.append(message)

    yield {"type": "token", "text": "\n\n_Stopped: that took too many steps._"}


def keep_latest_images(messages: list[dict]) -> None:
    """Screenshots are large: only the newest one stays in what the model reads,
    so a long session on someone's screen doesn't overflow its context."""
    seen_newest = False
    for message in reversed(messages):
        if message["role"] != "tool" or "images" not in message:
            continue
        if seen_newest:
            del message["images"]
            message["content"] += "\n(older screenshot removed)"
        seen_newest = True


UNATTENDED = (
    "Not done: this action needs the user's approval and they aren't here (this is a scheduled task). "
    "Tell them what you would do, so they can ask you when they're back."
)


async def run_tool(
    user: dict, tool: Tool | None, name: str, args: dict, unattended: bool = False
) -> AsyncIterator[dict]:
    """Runs one tool call, asking for approval first if needed.
    Ends with a {"type": "result"} event holding what the model gets back."""
    if tool is None:
        yield {"type": "result", "text": f"Error: there is no tool called {name}."}
        return

    label = tool.label(args)
    yield {"type": "tool_start", "label": label, "computer": tool.shows_computer}

    try:
        # A tool's own check, before anyone is asked to approve it. If it answers,
        # that answer goes to the model and the tool doesn't run.
        early = await tool.before(user, args) if tool.before else None
        if early is None and tool.risky and not user["full_access"] and unattended:
            yield {"type": "tool_end", "status": "declined"}
            yield {"type": "result", "text": UNATTENDED}
            return
        if early is None and tool.risky and not user["full_access"]:
            approval_id = approvals.open_request(user["id"])
            yield {"type": "approval", "id": approval_id, "label": label, "args": args}
            if not await approvals.wait(approval_id):
                yield {"type": "tool_end", "status": "declined"}
                yield {"type": "result", "text": "The user declined this action. Don't retry it."}
                return
        result = early if early is not None else await tool.run(user, **args)
        status = "done"
    except Exception as exc:
        log.warning("Tool %s failed: %r", name, exc)
        result, status = f"Error: {exc}", "error"

    images, card, keep = [], None, False
    if isinstance(result, Seen):
        result, images, keep = result.text, result.images, result.keep
    elif isinstance(result, Shown):
        result, card = result.text, result.card
    end = {"type": "tool_end", "status": status}
    if images:
        end["image"] = images[-1]  # the chat shows the user what the assistant saw
        if keep:
            end["keep"] = True
    if card:
        end["card"] = card
    yield end
    yield {"type": "result", "text": result, "images": images}
