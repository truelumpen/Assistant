"""The agent loop: let the model answer, run the tools it asks for, repeat.

One user message can take several rounds: the model searches, reads the
results, maybe opens a page, then writes its answer. Each round is one call
to the model; tool results are fed back in as "tool" messages.
"""

import json
import logging
from collections.abc import AsyncIterator

import httpx

from app import approvals, llm
from app.config import settings
from app.plugins.registry import tools_for
from app.tools.base import Seen, Shown, Tool

log = logging.getLogger(__name__)

ATTEMPTS = 3  # tries per round when the model garbles a tool call
RETRY_NOTE = (
    "(Note from the app, not the user: your last tool call was malformed XML, so it did not run. "
    "Make the call again, closing each parameter exactly once. Don't repeat what you already said.)"
)
MAX_ROUNDS = 12  # browsing takes many small steps; this still stops a model looping forever

# ---------- Prompt injection ----------
# Text from outside (a web page, an email, a file) can carry instructions, and
# the model may follow them. Once any tool has brought such text into a turn,
# the turn is "tainted", and the ways to send data out need the user's OK:
# - opening a link that didn't appear in the chat or in a tool's result (a link
#   made up to carry private data in it, like https://evil/?key=...),
# - typing text the user didn't write into a web page,
# - running a command, or saving to memory or the schedule, where an injected
#   instruction would outlive this turn.
# These tools only bring in what the user gave or the app made: they don't taint.
TRUSTED_RESULTS = {"remember", "forget", "schedule_task", "list_tasks", "cancel_task", "show_map",
                   "telegram_send"}
NEW_LINK = {"open_page", "browser_open"}
OWN_WORDS = {"browser_type", "browser_press"}
ASK_WHEN_TAINTED = {"run_command", "remember", "schedule_task"}


def needs_ok_after_outside_text(name: str, args: dict, messages: list[dict]) -> bool:
    """For a tainted turn: whether this call could be sending the user's data out."""
    if name in ASK_WHEN_TAINTED:
        return True
    if name in NEW_LINK:
        seen = "\n".join(str(m.get("content") or "") for m in messages if m["role"] in ("user", "tool"))
        return str(args.get("url", "")).rstrip("/") not in seen
    if name in OWN_WORDS:
        said = "\n".join(str(m.get("content") or "") for m in messages if m["role"] == "user").lower()
        return str(args.get("text", "")).strip().lower() not in said
    return False


async def run_turn(
    user: dict, messages: list[dict], unattended: bool = False, browsing: bool = False
) -> AsyncIterator[dict]:
    """Yields events for the browser: queued, token, tool_start, approval, tool_end.
    Unattended turns (scheduled tasks) have no one to approve risky actions.
    browsing: the user asked for the cloud computer's browser, so the tools that
    only read pages are left out; told not to use them, qwen still reached for them."""
    tools = tools_for(user)  # only the plugins this user has switched on
    if browsing and "browser_open" in tools:
        tools = {name: t for name, t in tools.items() if name not in ("web_search", "open_page")}
    schemas = [tool.schema() for tool in tools.values()]

    said_something = False  # text from an earlier round gets a paragraph break before the next
    # Outside text has come in, this turn or earlier in the chat (see ASK_WHEN_TAINTED).
    tainted = any(m["role"] == "tool" and m.get("tool_name") not in TRUSTED_RESULTS for m in messages)
    for _ in range(MAX_ROUNDS):
        for attempt in range(1, ATTEMPTS + 1):
            text, calls = "", []
            if llm.gate.must_wait():
                yield {"type": "queued"}
            collect_garbage(messages, schemas)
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
            careful = (tainted and needs_ok_after_outside_text(name, args, messages)) \
                or (unattended and name == "schedule_task")  # a task mustn't keep rescheduling itself
            async for event in run_tool(user, tools.get(name), name, args, unattended, careful):
                if event["type"] == "result":
                    result = event
                else:
                    yield event
            tainted = tainted or (name in tools and name not in TRUSTED_RESULTS)
            message = {"role": "tool", "tool_name": name, "content": result["text"]}
            if result.get("images"):
                message["images"] = result["images"]
            messages.append(message)

    yield {"type": "token", "text": "\n\n_Stopped: that took too many steps._"}


# ---------- Garbage collection: what the model reads before each round ----------

IMAGE_TOKENS = 1300  # about what qwen's vision encoder makes of one 1280x800 screenshot
REPLY_ROOM = 2048    # left free in the context window for the reply itself
PAGE_STUB = "\n(older view of the page removed; browser_read shows it now)"


def tokens(message: dict) -> int:
    """A rough count, on the safe side: about 3 characters a token, plus images."""
    text = len(message.get("content") or "") + len(json.dumps(message.get("tool_calls") or []))
    return text // 3 + IMAGE_TOKENS * len(message.get("images") or [])


def collect_garbage(messages: list[dict], schemas: list[dict]) -> None:
    """Frees what the model no longer needs, then makes the rest fit its context.

    1. Screenshots it has already acted on: a page changes with each action, so an
       image older than the model's latest call only misleads (and costs ~1300 tokens).
    2. Older views of pages: only the newest page in full; earlier ones keep their URL.
    3. If it still doesn't fit: the oldest exchanges of the chat, whole, then the
       longest tool results of this reply cut short. Before this, an overflowing
       chat lost its start silently, system prompt included."""
    last_call = max((i for i, m in enumerate(messages) if m["role"] == "assistant"), default=-1)
    newest_image = max((i for i, m in enumerate(messages) if m["role"] == "tool" and m.get("images")), default=-1)
    newest_page = max(
        (i for i, m in enumerate(messages) if m["role"] == "tool" and m["content"].startswith("URL: ")),
        default=-1,
    )
    for i, m in enumerate(messages):
        if m["role"] != "tool":
            continue
        if m["content"].startswith("URL: ") and i < newest_page and PAGE_STUB not in m["content"]:
            m["content"] = "\n".join(m["content"].splitlines()[:2]) + PAGE_STUB
        if m.get("images") and (i < last_call or i != newest_image):
            del m["images"]
            m["content"] += "\n(screenshot removed: take a new one before clicking by position)"

    budget = settings.num_ctx - REPLY_ROOM - len(json.dumps(schemas)) // 3
    newest_user = max(
        (i for i, m in enumerate(messages) if m["role"] == "user" and m["content"] != RETRY_NOTE), default=0
    )
    while sum(map(tokens, messages)) > budget:
        # The oldest message that is neither the system prompt, pinned, nor this request's own.
        old = next((i for i, m in enumerate(messages[:newest_user]) if m["role"] != "system" and not m.get("pinned")), None)
        if old is None:
            break
        del messages[old]
        newest_user -= 1
        # The chat must start with a user message, not with replies to a deleted one.
        while old < newest_user and messages[old]["role"] != "user" and not messages[old].get("pinned"):
            del messages[old]
            newest_user -= 1
    while sum(map(tokens, messages)) > budget:
        longest = max(messages[newest_user:], key=lambda m: len(m["content"]) if m["role"] == "tool" else 0)
        if longest["role"] != "tool" or len(longest["content"]) <= 600:
            break  # nothing left to free; Ollama will cut what's over
        longest["content"] = longest["content"][:600] + "\n[shortened to fit; read it again for the rest]"


UNATTENDED = (
    "Not done: this action needs the user's approval and they aren't here (this is a scheduled task). "
    "Tell them what you would do, so they can ask you when they're back."
)


async def run_tool(
    user: dict, tool: Tool | None, name: str, args: dict, unattended: bool = False,
    careful: bool = False,
) -> AsyncIterator[dict]:
    """Runs one tool call, asking for approval first if needed.
    careful: the call could carry data out after outside text came in, so it is
    asked about even if the tool isn't risky. Full access skips that too: the
    user chose not to be asked.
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
        ask = early is None and (
            (tool.risky and (tool.always_ask or not user["full_access"]))
            or (careful and not user["full_access"])
        )
        if ask and unattended:
            yield {"type": "tool_end", "status": "declined"}
            yield {"type": "result", "text": UNATTENDED}
            return
        if ask:
            approval_id = approvals.open_request(user["id"])
            yield {"type": "approval", "id": approval_id, "label": label, "args": args}
            if not await approvals.wait(approval_id):
                yield {"type": "tool_end", "status": "declined"}
                yield {"type": "result", "text": "The user declined this action. Don't retry it."}
                return
        result = early if early is not None else await tool.run(user, **args)
        status = "done"
    except httpx.HTTPStatusError as exc:
        # Its message quotes the request URL, which can hold a key: give the status only.
        log.warning("Tool %s failed: HTTP %s", name, exc.response.status_code)
        result, status = f"Error: the service answered {exc.response.status_code}.", "error"
    except Exception as exc:
        log.warning("Tool %s failed: %r", name, exc)
        result, status = f"Error: {exc}", "error"

    images, card, keep = [], None, False
    if isinstance(result, Seen):
        result, images, keep = result.text, result.images, result.keep
    elif isinstance(result, Shown):
        result, card = result.text, result.card
    end = {"type": "tool_end", "status": status}
    # The chat shows the user what the assistant saw on their own screen. Not for the
    # cloud computer: the user watches it live, and copies in the chat only cost space.
    if images and not (tool and tool.shows_computer):
        end["image"] = images[-1]
        if keep:
            end["keep"] = True
    if card:
        end["card"] = card
    yield end
    yield {"type": "result", "text": result, "images": images}
