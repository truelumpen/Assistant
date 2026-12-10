"""The agent loop: let the model answer, run the tools it asks for, repeat.

One user message can take several rounds: the model searches, reads the
results, maybe opens a page, then writes its answer. Each round is one call
to the model; tool results are fed back in as "tool" messages.
"""

import asyncio
import hashlib
import json
import logging
import re
import secrets
from collections.abc import AsyncIterator, Callable

import httpx

from app import approvals, catalog, llm
from app.auth import load_user
from app.config import settings
from app.plugins import computer
from app.tools.base import Seen, Shown, Tool

log = logging.getLogger(__name__)

ATTEMPTS = 3  # tries per round when the model garbles a tool call, or Ollama drops the reply
RETRY_WAIT = 2  # seconds before asking a dropped reply again, times the attempt: Ollama may be reloading
RETRY_NOTE = (
    "(Note from the app, not the user: your last tool call was malformed XML, so it did not run. "
    "Make the call again, closing each parameter exactly once. Don't repeat what you already said.)"
)

CUT_OFF_NOTE = (
    "(Note from the app, not the user: a connection problem cut your reply off, and any tool call in it "
    "did not run. Go on from where it stopped. Don't repeat what you already said.)"
)

# ---------- Prompt injection ----------
# Text from outside (a web page, an email, a file the user attached) can carry
# instructions, and the model may follow them. Once such text is in a chat, the
# chat is "tainted", and the ways to send data out need the user's OK:
# - opening a link that didn't appear in the chat or in a tool's result (a link
#   made up to carry private data in it, like https://evil/?key=...),
# - handing words the user didn't write to someone else: typed into a web page,
#   or sent to a search engine or to Google Maps as what to look for,
# - running a command, or saving to memory or the schedule, where an injected
#   instruction would outlive this turn.
# Being tainted is remembered with the chat (chats.outside_text), so it holds in
# later turns and after old messages have been trimmed away.
# This narrows what injected text can do in "Ask me first" mode. It doesn't stop
# the model from being fooled, and full permission skips these questions too.
#
# These tools only bring in what the user gave or the app made: they don't taint.
TRUSTED_RESULTS = {"use_tools", "remember", "forget", "schedule_task", "list_tasks", "cancel_task", "show_map",
                   "telegram_send"}
NEW_LINK = {"open_page", "browser_open"}
# Tools that pass text on to someone else, and the arguments that carry it.
SENDS_TEXT = {
    "browser_type": ("text",), "browser_press": ("text",),
    "web_search": ("query",), "show_map": ("place", "origin", "destination"),
}
ASK_WHEN_TAINTED = {"run_command", "remember", "schedule_task"}


def brings_outside_text(message: dict) -> bool:
    """A tool's result from outside, or a message of the user's with a file on it."""
    if message["role"] == "tool":
        return message.get("tool_name") not in TRUSTED_RESULTS
    return bool(message.get("outside"))


def own_words(messages: list[dict]) -> str:
    """What the user typed themselves: not the files attached to their messages
    (kept apart as "own", see chat.to_model_message) and not the app's notes."""
    return "\n".join(
        str(m.get("own", m.get("content") or "")) for m in messages if m["role"] == "user" and not is_note(m)
    ).lower()


def needs_ok_after_outside_text(name: str, args: dict, messages: list[dict]) -> bool:
    """For a tainted turn: whether this call could be sending the user's data out."""
    if name in ASK_WHEN_TAINTED:
        return True
    if name in NEW_LINK:
        seen = "\n".join(str(m.get("content") or "") for m in messages if m["role"] in ("user", "tool"))
        return str(args.get("url", "")).rstrip("/") not in seen
    if name in SENDS_TEXT:
        said = own_words(messages)
        sent = [str(args.get(key) or "").strip().lower() for key in SENDS_TEXT[name]]
        return any(text and text not in said for text in sent)
    return False


async def run_turn(
    user: dict, messages: list[dict], unattended: bool = False, browsing: bool = False, tainted: bool = False,
) -> AsyncIterator[dict]:
    """Yields events for the browser: queued, token, tool_start, approval, tool_end.
    Unattended turns (scheduled tasks) have no one to approve risky actions.
    browsing: the user asked for the cloud computer's browser, so the tools that
    only read pages are left out; told not to use them, qwen still reached for them.
    tainted: outside text was in this chat before (see "Prompt injection" above)."""
    # What the tools learn about the reply they're called from: which one it is (the
    # cloud browser serves one at a time) and what the model has in front of it.
    user = {**user, "turn": secrets.token_hex(6), "messages": messages}
    try:
        async for event in _run_turn(user, messages, unattended, browsing, tainted):
            yield event
    finally:
        computer.let_go(user)  # also when the reply is stopped halfway


async def _run_turn(
    user: dict, messages: list[dict], unattended: bool, browsing: bool, tainted: bool
) -> AsyncIterator[dict]:
    toolbox = catalog.Toolbox(user, messages, browsing)
    catalog.add_guides(messages, toolbox)
    meter = Meter()
    said_something = False  # text from an earlier round gets a paragraph break before the next
    # Outside text has come in, this turn or earlier in the chat (see "Prompt injection").
    tainted = tainted or any(brings_outside_text(m) for m in messages)
    nudges, refused, results = 0, 0, {}  # results: call -> fingerprints of what it returned
    for round_no in range(MAX_ROUNDS + 1):
        wrap_up = round_no == MAX_ROUNDS or refused >= REFUSALS
        if wrap_up:
            # Out of steps, or stuck: no tools this round, only a report of where things stand.
            messages.append({"role": "user", "content": WRAP_UP})
        tools = {} if wrap_up else toolbox.tools()
        schemas = [tool.schema() for tool in tools.values()]
        for attempt in range(1, ATTEMPTS + 1):
            text, calls, end = "", [], {}
            if llm.gate.must_wait():
                yield {"type": "queued"}
            sent = collect_garbage(messages, schemas, meter)
            try:
                # The GPU slot is held only while the model generates, never while a tool
                # runs or an approval waits, so one slow user can't block everyone else.
                async with llm.gate.slot():
                    async for kind, value in llm.stream_chat(messages, schemas, think=bool(user.get("reasoning"))):
                        if kind == "text":
                            if not text and said_something:
                                yield {"type": "token", "text": "\n\n"}
                            text += value
                            yield {"type": "token", "text": value}
                        elif kind == "tool_call":
                            calls.append(value)
                        else:
                            end = value
                break
            except llm.ModelOutputError as exc:
                # A garbled tool call. Ask again; if words already reached the user,
                # keep them and tell the model its call didn't run, so it neither
                # repeats itself nor believes the action happened.
                if attempt == ATTEMPTS:
                    raise
                log.warning("Retrying a round after bad model output: %s", exc)
                note = RETRY_NOTE
            except (httpx.TransportError, httpx.HTTPStatusError, llm.ReplyCutOff) as exc:
                # Ollama dropped the connection, is restarting, or is loading the model
                # again. Worth a short wait: one hiccup mustn't end a twenty-step task.
                answered = getattr(exc, "response", None)
                if attempt == ATTEMPTS or (answered is not None and answered.status_code < 500):
                    raise
                log.warning("Retrying a round after losing the model: %r", exc)
                await asyncio.sleep(RETRY_WAIT * attempt)
                note = CUT_OFF_NOTE if text else None
            if text:
                said_something = True
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": note})
            elif note == RETRY_NOTE and messages[-1].get("content") != RETRY_NOTE:
                # Nothing said yet. The same prompt gives the same broken call
                # (qwen adds a stray </parameter>), so it needs the note too.
                messages.append({"role": "user", "content": RETRY_NOTE})
        meter.learn(sent, end.get("prompt_tokens"))

        if wrap_up:
            # Calls made anyway are not run. Words are what this round is for.
            messages.append({"role": "assistant", "content": text})
            if not text:
                yield {"type": "token", "text": ("\n\n" if said_something else "") + STOPPED}
            return

        said_something = said_something or bool(text)
        # Ollama wants each call wrapped as {"function": {...}}. Without the wrapper
        # it shows the model its own earlier calls with no name, and the model
        # copies that: a call with an empty name, which Ollama can't parse.
        messages.append({"role": "assistant", "content": text, "tool_calls": [{"function": c} for c in calls]})
        if not calls:
            turn = this_turn(messages)
            if nudges >= NUDGES or not stalled(text, end.get("reason"), turn):
                if not said_something and not any(m["role"] == "tool" for m in turn):
                    yield {"type": "token", "text": NO_REPLY}  # never an empty bubble
                return
            # It said what it would do next, then stopped (or ran out of room) without
            # doing it. Most often in long browsing turns; the user had to say "go on".
            nudges += 1
            log.info("Nudging a stalled reply (%s)", end.get("reason"))
            messages.append({"role": "user", "content": NUDGE if said_something or len(turn) > 1 else EMPTY_NOTE})
            continue

        for call in calls:
            name, args = call["name"], call.get("arguments")
            if not isinstance(args, dict):
                args = {}  # "arguments": null, or a bare string
            key = json.dumps([name, args], sort_keys=True)
            if going_round(results.get(key, [])):
                # The same call already gave the same result twice: a third won't differ.
                refused += 1
                messages.append({"role": "tool", "tool_name": name, "content": LOOP_NOTE})
                continue
            result = {}
            careful = (tainted and needs_ok_after_outside_text(name, args, messages)) \
                or (unattended and name == "schedule_task")  # a task mustn't keep rescheduling itself

            # Looked up afresh, now and again after an approval: a plugin switched off or
            # a connector removed since the turn began (or while the question was on
            # screen) must not run from the copy this turn started with.
            def current(name=name):
                return tools.get(name) if name == "use_tools" else toolbox.fresh(name)

            tool = current()
            async for event in run_tool(user, tool, name, args, unattended, careful, current):
                if event["type"] == "result":
                    result = event
                else:
                    yield event
            results.setdefault(key, []).append(fingerprint(result))
            tainted = tainted or (tool is not None and name not in TRUSTED_RESULTS)
            message = {"role": "tool", "tool_name": name, "content": result["text"]}
            if result.get("images"):
                message["images"] = result["images"]
            messages.append(message)


# ---------- Keeping a long task going ----------

# Above this many rounds a task is more likely stuck than progressing. The last
# round has no tools: the model says what's done and what's left.
MAX_ROUNDS = 30
NUDGES = 2     # times a reply that stopped mid-task is told to go on
REFUSALS = 3   # repeated calls refused before the turn is wrapped up
NUDGE = (
    "(Note from the app, not the user: you said what you'd do next but didn't call a tool, so nothing "
    "happened. Call the tool now. If the task is finished, give your final answer instead.)"
)
LOOP_NOTE = (
    "Not run: you made this exact call twice already and got the same result both times. Try something "
    "different (another tool, another element, a screenshot), or tell the user what's stopping you."
)
WRAP_UP = (
    "(Note from the app, not the user: that's the limit of steps for this message. Don't call tools. "
    "In two or three sentences, tell the user what's done and what's left; they can say continue.)"
)
EMPTY_NOTE = "(Note from the app, not the user: your reply came out empty. Answer the user's message now.)"
NO_REPLY = "_I couldn't put a reply together. Please ask again._"
STOPPED = "_Stopped: this was going round in circles. Tell me how to go on, or say continue._"
# The end of a reply that announces a next step: "Let me click on option 3:".
ANNOUNCES = re.compile(
    r"(\b(let me|let's|i'll|i will|i'm going to|i am going to|i need to|now i|next,? i)\b[^.!?\n]*[.:]?|:)\s*$",
    re.IGNORECASE,
)


def stalled(text: str, reason: str | None, turn: list[dict]) -> bool:
    """Whether a reply without tool calls stopped before the task was done."""
    if reason == "length" or not text.strip():
        return True  # cut off by the context window, or nothing at all: not finished
    if not any(m["role"] == "tool" for m in turn):
        return False  # a plain answer, or a question before any work
    return bool(ANNOUNCES.search(text.strip().splitlines()[-1][-200:]))


def fingerprint(result: dict) -> str:
    return hashlib.sha256((result.get("text", "") + "".join(result.get("images") or [])).encode()).hexdigest()


def going_round(fingerprints: list[str]) -> bool:
    return len(fingerprints) >= 2 and fingerprints[-1] == fingerprints[-2]


# ---------- Garbage collection: what the model reads before each round ----------

# Measured on qwen3.5:9b: past this many prompt tokens it more
# often stops mid-task. The window itself (num_ctx) is larger, for the reply.
CONTEXT_BUDGET = 12000
IMAGE_TOKENS = 1300  # about what qwen's vision encoder makes of one 1280x800 screenshot
REPLY_ROOM = 4096    # left free in the window for the reply: quiz reasoning ran to ~1,000 tokens
PAGE_STUB = "\n(older view of the page removed; browser_read shows it now)"
KEEP_ROUNDS = 4      # this many latest rounds of a task keep their tool results whole


class Meter:
    """Turns the rough estimate below into real tokens: after each round, Ollama
    says what the prompt actually cost, and the next estimate is scaled to match."""

    def __init__(self):
        self.scale = 1.0

    def learn(self, estimate: int, actual: int | None) -> None:
        if actual and estimate:
            self.scale = min(2.0, max(0.7, actual / estimate))


def tokens(message: dict) -> int:
    """A rough count, on the safe side: about 3 characters a token, plus images."""
    text = len(message.get("content") or "") + len(json.dumps(message.get("tool_calls") or []))
    return text // 3 + IMAGE_TOKENS * len(message.get("images") or [])


def collect_garbage(messages: list[dict], schemas: list[dict], meter: Meter | None = None) -> int:
    """Frees what the model no longer needs, then makes the rest fit the budget.
    Returns the estimated prompt size, for the meter.

    1. Screenshots it has already acted on: a page changes with each action, so an
       image older than the model's latest call only misleads (and costs ~1300 tokens).
    2. Older views of pages: only the newest page in full; earlier ones keep their URL.
    If it's still over the budget, in this order, until it fits:
    3. Earlier replies' steps shrink to their first line; their words stay.
    4. The oldest exchanges of the chat go, whole (never the system prompt or pinned ones).
    5. This task's older steps shrink to a line, keeping the latest KEEP_ROUNDS whole.
    6. The longest results left are cut short.
    7. This task's oldest steps go, leaving a note that they happened.
    8. Whatever is longest (a pasted wall of text, an attached document) is cut."""
    scale = meter.scale if meter else 1.0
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

    budget = min(CONTEXT_BUDGET, settings.num_ctx - REPLY_ROOM)
    tool_tokens = len(json.dumps(schemas)) // 3 if schemas else 0

    def size() -> int:
        return int((sum(map(tokens, messages)) + tool_tokens) * scale)

    def fits() -> bool:
        return size() <= budget

    newest_user = newest_request(messages)
    # 3. Earlier replies' steps.
    for m in messages[:newest_user]:
        if fits():
            break
        shorten(m, 150)
    # 4. The oldest exchanges.
    while not fits():
        old = next((i for i, m in enumerate(messages[:newest_user]) if m["role"] != "system" and not m.get("pinned")), None)
        if old is None:
            break
        del messages[old]
        newest_user -= 1
        # The chat must start with a user message, not with replies to a deleted one.
        while old < newest_user and messages[old]["role"] != "user" and not messages[old].get("pinned"):
            del messages[old]
            newest_user -= 1
    # 5. This task's older steps.
    calls = [i for i, m in enumerate(messages) if i > newest_user and m["role"] == "assistant"]
    older = calls[-KEEP_ROUNDS] if len(calls) > KEEP_ROUNDS else newest_user + 1
    for m in messages[newest_user + 1:older]:
        if fits():
            break
        shorten(m, 200)
    # 6. The longest results.
    while not fits():
        longest = max(messages[newest_user:], key=lambda m: len(m["content"]) if m["role"] == "tool" else 0)
        if longest["role"] != "tool" or len(longest["content"]) <= CUT + len(CUT_NOTE):
            break
        longest["content"] = longest["content"][:CUT] + CUT_NOTE
    # 7. This task's oldest steps, whole rounds, leaving a note.
    dropped = 0
    while not fits() and sum(m["role"] == "assistant" for m in messages[newest_user + 1:]) > 2:
        first = newest_user + 1
        if messages[first].get("dropped"):
            first += 1  # the note itself stays
        dropped += messages[first]["role"] == "assistant"  # not the app's own notes between steps
        del messages[first]  # the call, then its results
        while first < len(messages) and messages[first]["role"] == "tool":
            del messages[first]
    if dropped:
        note = messages[newest_user + 1] if messages[newest_user + 1].get("dropped") else None
        if note is None:
            note = {"role": "user", "content": "", "dropped": 0}
            messages.insert(newest_user + 1, note)
        note["dropped"] += dropped
        note["content"] = DROPPED.format(note["dropped"])
    # 8. The last resort. Until here only tool results were cut; a message of the user's
    # own (20,000 characters, plus up to five documents) can alone be larger than the window.
    while not fits():
        longest = max((m for m in messages if m["role"] != "system" and not m.get("pinned")),
                      key=lambda m: len(m["content"]), default=None)
        if longest is None or len(longest["content"]) <= KEEP_CHARS + len(FIT_NOTE):
            log.warning("The prompt is over the budget and nothing is left to cut (%s tokens)", size())
            break
        spare = int((size() - budget) * 3 / scale) + len(FIT_NOTE) + 3
        longest["content"] = longest["content"][:max(KEEP_CHARS, len(longest["content"]) - spare)] + FIT_NOTE
    return sum(map(tokens, messages)) + tool_tokens  # unscaled: the meter compares it with the real count


CUT = 600
CUT_NOTE = "\n[shortened to fit; read it again for the rest]"
DROPPED = "(Note from the app: {} earlier steps of this task were removed to save space. Don't redo them.)"
KEEP_CHARS = 1500  # step 8 leaves at least this much of any message
FIT_NOTE = "\n[the rest was too long to fit and was left out]"


def is_note(message: dict) -> bool:
    return message["role"] == "user" and message["content"].startswith("(Note from the app")


def newest_request(messages: list[dict]) -> int:
    """Where the user's newest own message is (the app's notes to the model don't count)."""
    return max((i for i, m in enumerate(messages) if m["role"] == "user" and not is_note(m)), default=0)


def this_turn(messages: list[dict]) -> list[dict]:
    """What the reply in progress has added: everything after the user's newest message.
    Found by looking each time, never by a remembered position: garbage collection
    deletes older messages, and every position after them shifts."""
    return messages[newest_request(messages) + 1:]


def shorten(message: dict, chars: int) -> None:
    """A step cut down to what says what happened: a tool result's start, the end of
    the model's words (where it says what it does next)."""
    text = message.get("content") or ""
    if len(text) <= chars or message["role"] not in ("tool", "assistant") or message.get("pinned"):
        return
    if message["role"] == "tool":
        message["content"] = text[:chars] + " […]"
    elif message.get("tool_calls"):
        message["content"] = "[…] " + text[-chars:]


TOOL_TIMEOUT = 200  # seconds; above every tool's own limit (the user's computer gets 170)
UNATTENDED = (
    "Not done: this action needs the user's approval and they aren't here (this is a scheduled task). "
    "Tell them what you would do, so they can ask you when they're back."
)
GONE = "Not done: this is not available any more (it was switched off or disconnected)."


async def run_tool(
    user: dict, tool: Tool | None, name: str, args: dict, unattended: bool = False,
    careful: bool = False, current: Callable[[], Tool | None] | None = None,
) -> AsyncIterator[dict]:
    """Runs one tool call, asking for approval first if needed.

    Who is asked:
    - With someone there: risky tools, and "careful" calls (ones that could carry
      data out after outside text came in), unless the user chose full permission.
      Third-party tools (always_ask) are asked about whatever the setting.
    - Unattended (a scheduled task): there is no one to ask, so all of those are
      declined. Full permission doesn't change that: it is the user's choice not
      to be asked while they are there to watch, not leave to act while they're away.

    The user's settings are read here, per call, not taken from the copy the turn
    began with: switching back to "Ask me first" counts from the next action on,
    and a deleted account runs nothing more.
    current: looks the tool up again after an approval (see run_turn).
    Ends with a {"type": "result"} event holding what the model gets back."""
    if tool is None:
        yield {"type": "result", "text": f"Error: there is no tool called {name}."}
        return
    account = load_user(user["id"])
    if account is None:
        yield {"type": "result", "text": "Not done: this account was deleted."}
        return

    label = tool.label(args)
    yield {"type": "tool_start", "label": label, "computer": tool.shows_computer}

    try:
        # A tool's own check, before anyone is asked to approve it. If it answers,
        # that answer goes to the model and the tool doesn't run.
        early = await tool.before(user, args) if tool.before else None
        needs_ok = early is None and (tool.risky or careful)
        asks = needs_ok and (tool.always_ask or not account["full_access"])
        # A scheduled run does what a chat would do without asking: everything, with
        # full permission. What a chat would ask about is declined, since nobody is
        # there to answer. And a task never schedules another: it could go on for ever.
        if unattended and (asks or name == "schedule_task"):
            yield {"type": "tool_end", "status": "declined"}
            yield {"type": "result", "text": UNATTENDED}
            return
        if asks:
            approval_id = approvals.open_request(user["id"])
            try:
                yield {"type": "approval", "id": approval_id, "label": label, "args": args}
                approved = await approvals.wait(approval_id)
            finally:
                approvals.close(approval_id)  # also when the user closed the tab instead of answering
            if not approved:
                yield {"type": "tool_end", "status": "declined"}
                yield {"type": "result", "text": "The user declined this action. Don't retry it."}
                return
            # The question may have waited minutes. What runs is the tool as it stands now.
            tool = current() if current else tool
            if tool is None or load_user(user["id"]) is None:
                yield {"type": "tool_end", "status": "declined"}
                yield {"type": "result", "text": GONE}
                return
        # No tool may hang a reply for good: each has its own limits, this one is the net under them.
        result = early if early is not None else await asyncio.wait_for(tool.run(user, **args), TOOL_TIMEOUT)
        status = "done"
    except TimeoutError:
        log.warning("Tool %s timed out", name)
        result, status = f"Error: no answer after {TOOL_TIMEOUT} seconds, so it was stopped.", "error"
    except httpx.HTTPStatusError as exc:
        # Its message quotes the request URL, which can hold a key: give the status only.
        log.warning("Tool %s failed: HTTP %s", name, exc.response.status_code)
        result, status = f"Error: the service answered {exc.response.status_code}.", "error"
    except Exception as exc:
        log.warning("Tool %s failed: %r", name, exc)
        result, status = f"Error: {exc}", "error"
    if not isinstance(result, str | Seen | Shown):
        result = str(result)  # e.g. a connector that returned nothing: the model's messages are text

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
