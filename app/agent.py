"""The agent loop: let the model answer, run the tools it asks for, repeat.

One user message can take several rounds: the model searches, reads the
results, maybe opens a page, then writes its answer. Each round is one call
to the model; tool results are fed back in as "tool" messages.
"""

import logging
from collections.abc import AsyncIterator

from app import approvals, llm
from app.plugins.registry import tools_for
from app.tools.base import Tool

log = logging.getLogger(__name__)

MAX_ROUNDS = 12  # browsing takes many small steps; this still stops a model looping forever


async def run_turn(user: dict, messages: list[dict]) -> AsyncIterator[dict]:
    """Yields events for the browser: queued, token, tool_start, approval, tool_end."""
    tools = tools_for(user)  # only the plugins this user has switched on
    schemas = [tool.schema() for tool in tools.values()]

    said_something = False  # text from an earlier round gets a paragraph break before the next
    for _ in range(MAX_ROUNDS):
        for attempt in (1, 2):
            text, calls = "", []
            if llm.gate.must_wait():
                yield {"type": "queued"}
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
                # A garbled tool call: ask once more, unless words already reached the user.
                if text or attempt == 2:
                    raise
                log.warning("Retrying a round after bad model output: %s", exc)

        said_something = said_something or bool(text)
        messages.append({"role": "assistant", "content": text, "tool_calls": calls})
        if not calls:
            return

        for call in calls:
            name, args = call["name"], call.get("arguments") or {}
            result = ""
            async for event in run_tool(user, tools.get(name), name, args):
                if event["type"] == "result":
                    result = event["text"]
                else:
                    yield event
            messages.append({"role": "tool", "tool_name": name, "content": result})

    yield {"type": "token", "text": "\n\n_Stopped: that took too many steps._"}


async def run_tool(user: dict, tool: Tool | None, name: str, args: dict) -> AsyncIterator[dict]:
    """Runs one tool call, asking for approval first if needed.
    Ends with a {"type": "result"} event holding the text for the model."""
    if tool is None:
        yield {"type": "result", "text": f"Error: there is no tool called {name}."}
        return

    label = tool.label(args)
    yield {"type": "tool_start", "label": label, "computer": tool.shows_computer}

    if tool.risky and not user["full_access"]:
        approval_id = approvals.open_request(user["id"])
        yield {"type": "approval", "id": approval_id, "label": label, "args": args}
        if not await approvals.wait(approval_id):
            yield {"type": "tool_end", "status": "declined"}
            yield {"type": "result", "text": "The user declined this action. Don't retry it."}
            return

    try:
        result = await tool.run(user, **args)
        status = "done"
    except Exception as exc:
        log.warning("Tool %s failed: %r", name, exc)
        result, status = f"Error: {exc}", "error"

    yield {"type": "tool_end", "status": status}
    yield {"type": "result", "text": result}
