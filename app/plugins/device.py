"""My computer: the assistant runs commands and reads files on the user's own
Linux or Mac, through a small bridge program they run there (bridge/).

How the pieces talk:
1. Pairing. Switching the plugin on shows a one-line command with a one-time
   code. The bridge trades the code for a device token, which it keeps in
   ~/.config. We store only the token's hash; Disconnect deletes it.
2. Jobs. The bridge keeps asking "anything for me?" (a long poll: the request
   waits up to 25 s for an answer). When a tool runs, its job is handed to that
   waiting request; the bridge does it and posts the result back.

The bridge only ever connects out, over HTTPS, so nothing on the user's
computer has to be reachable from the internet.
"""

import asyncio
import hashlib
import re
import secrets
import time
from dataclasses import dataclass, field

from app import llm
from app.config import settings
from app.plugins import store
from app.tools.base import Seen, Tool, has_current_view

PLUGIN_ID = "device"
PAIR_TTL = 600     # seconds a pairing code stays valid
POLL_WAIT = 25     # how long one "anything for me?" request waits
ONLINE_GRACE = 40  # a bridge that asked this recently counts as connected
RECONNECT_WAIT = 20  # after a server restart the bridge needs a moment to come back

_codes: dict[str, tuple[int, float]] = {}  # pairing code -> (user id, expiry time)


# ---------- Pairing ----------


def new_code(codes: dict[str, tuple[int, float]], user_id: int, ttl: int, size: int) -> str:
    """A one-time code for this user. Codes nobody used are dropped here once they
    expire; otherwise each press of Connect would stay in memory until a restart."""
    now = time.time()
    for old in [c for c, (_, expires) in codes.items() if expires < now]:
        del codes[old]
    code = secrets.token_urlsafe(size)
    codes[code] = (user_id, now + ttl)
    return code


def forget_codes(codes: dict[str, tuple[int, float]], user_id: int) -> None:
    """Drops this user's unused codes: after Disconnect, a code handed out earlier
    must not connect anything again."""
    for code in [c for c, (owner, _) in codes.items() if owner == user_id]:
        del codes[code]


def unpair(user_id: int) -> None:
    """Disconnect: besides the token (deleted by the caller), everything in memory
    that could still reach the computer goes too. Unused pairing codes; jobs
    queued for the bridge; and the tool calls waiting on them, which are told."""
    forget_codes(_codes, user_id)
    link = _links.pop(user_id, None)
    for future in (link.results.values() if link else []):
        if not future.done():
            future.set_result({"error": "The user's computer was disconnected."})


def pair_command(user_id: int) -> str:
    code = new_code(_codes, user_id, PAIR_TTL, 9)
    return (
        f"curl -fsSL {settings.base_url}/bridge.py -o assistant-bridge.py"
        f" && python3 assistant-bridge.py pair {code}"
    )


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def pair(code: str, device_name: str) -> str | None:
    """Trades a pairing code for a device token, or None if the code is wrong or old."""
    user_id, expires = _codes.pop(code, (None, 0))
    if user_id is None or expires < time.time():
        return None
    # The user id up front lets us find whose token it is without a lookup table.
    token = f"{user_id}.{secrets.token_urlsafe(32)}"
    store.save_credentials(user_id, PLUGIN_ID, {"token_hash": _hash(token), "name": device_name[:60]})
    return token


def device_owner(token: str) -> int | None:
    """The user a device token belongs to, if it's still valid."""
    user_id, _, _ = token.partition(".")
    if not user_id.isdigit():
        return None
    saved = store.credentials(int(user_id), PLUGIN_ID)
    if not saved or not secrets.compare_digest(saved["token_hash"], _hash(token)):
        return None
    return int(user_id)


# ---------- Jobs ----------


@dataclass
class Link:
    """One user's bridge: jobs waiting for it, and results we're waiting for."""
    jobs: asyncio.Queue = field(default_factory=asyncio.Queue)
    results: dict[str, asyncio.Future] = field(default_factory=dict)
    last_seen: float = 0


_links: dict[int, Link] = {}


def is_online(user_id: int) -> bool:
    link = _links.get(user_id)
    return link is not None and time.time() - link.last_seen < ONLINE_GRACE


def waiting_for(user_id: int, job_id: str) -> bool:
    """Whether a tool call still waits for this job's result. The bridge asks while
    a command runs; "no" (the reply was stopped, or gave up) tells it to stop the command."""
    link = _links.get(user_id)
    return link is not None and job_id in link.results


async def next_job(user_id: int) -> dict | None:
    """Called by the bridge's long poll: a job, or None after POLL_WAIT seconds."""
    link = _links.setdefault(user_id, Link())
    link.last_seen = time.time()
    try:
        async with asyncio.timeout(POLL_WAIT):
            while True:
                job = await link.jobs.get()
                # Nobody waits for its result any more: the tool call gave up (the bridge
                # was away too long). Running a command minutes after it was approved,
                # with its output going nowhere, is worse than not running it.
                if job["id"] in link.results:
                    return job
    except TimeoutError:
        return None
    finally:
        link.last_seen = time.time()


def finish_job(user_id: int, job_id: str, result: dict) -> bool:
    link = _links.get(user_id)
    future = link.results.get(job_id) if link else None
    if future is None or future.done():
        return False
    future.set_result(result)
    return True


async def wait_online(user_id: int) -> bool:
    """True once the bridge is connected, waiting briefly for it if it isn't yet."""
    deadline = time.time() + RECONNECT_WAIT
    while not is_online(user_id):
        if time.time() > deadline:
            return False
        await asyncio.sleep(0.5)
    return True


async def run_job(user: dict, job: dict, timeout: float = 150) -> dict:
    if not await wait_online(user["id"]):
        raise RuntimeError(
            "The user's computer isn't connected. Ask them to start the bridge "
            "(python3 assistant-bridge.py) in a terminal."
        )
    link = _links[user["id"]]
    job_id = secrets.token_hex(8)
    future = asyncio.get_running_loop().create_future()
    link.results[job_id] = future
    await link.jobs.put({"id": job_id, **job})
    try:
        result = await asyncio.wait_for(future, timeout)
    except TimeoutError:
        raise RuntimeError("The user's computer didn't answer in time.") from None
    finally:
        link.results.pop(job_id, None)
    if result.get("error"):
        raise RuntimeError(result["error"])
    return result


# ---------- Tools ----------


async def device_run(user: dict, command: str) -> str:
    result = await run_job(user, {"type": "shell", "command": command})
    return f"Exit code: {result['exit_code']}\n{result['output']}"


async def device_read_file(user: dict, path: str) -> str:
    return (await run_job(user, {"type": "read", "path": path}))["output"]


async def device_list_files(user: dict, path: str = "~") -> str:
    return (await run_job(user, {"type": "list", "path": path}))["output"]


async def device_write_file(user: dict, path: str, content: str) -> str:
    return (await run_job(user, {"type": "write", "path": path, "content": content}))["output"]


async def _screen(user: dict, action: str, **details) -> Seen:
    if not await llm.supports_vision():
        raise RuntimeError("The current model can't see images, so it can't use the screen.")
    result = await run_job(user, {"type": "screen", "action": action, **details})
    return Seen(result["output"], [result["image"]] if result.get("image") else [])


async def device_screenshot(user: dict) -> Seen:
    return await _screen(user, "screenshot")


async def look_first(user: dict, args: dict) -> Seen | None:
    """Runs before a screen action is approved. Screenshots aren't kept with the
    chat, so in a new message the model only remembers its own words about the
    screen: acting on that is guessing. Unless the newest thing it got from the
    screen is a screenshot it still has in front of it, it gets a screenshot
    instead of the action, and nobody approves a blind click."""
    if has_current_view(user, "device_"):
        return None
    shot = await device_screenshot(user)
    return Seen(
        "Nothing was done yet: you hadn't seen the screen. Here it is now. "
        "Call the tool again with positions taken from this screenshot.",
        shot.images,
    )


def spot(value) -> int:
    """A screen position from the model, made safe: 0-1000. Small models sometimes
    send "750", or a range like [750, 839] (an element's edges): use its middle."""
    numbers = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", str(value))]
    if not numbers:
        raise ValueError(f"Positions must be numbers from 0 to 1000, not {value!r}.")
    return round(min(1000, max(0, sum(numbers) / len(numbers))))


async def device_click(user: dict, x, y, button: str = "left", double: bool = False) -> Seen:
    button = "right" if button == "right" else "left"
    return await _screen(user, "click", x=spot(x), y=spot(y), button=button, double=bool(double))


async def device_scroll(user: dict, x=500, y=500, direction: str = "down") -> Seen:
    direction = "up" if direction == "up" else "down"
    return await _screen(user, "scroll", x=spot(x), y=spot(y), direction=direction)


async def device_type(user: dict, text: str) -> Seen:
    return await _screen(user, "type", text=text)


async def device_key(user: dict, keys: str) -> Seen:
    return await _screen(user, "key", keys=keys)


PATH = {"type": "string", "description": "A path on the user's computer; ~ is their home folder"}
# Vision models give positions this way natively, and it fits any screen size.
SPOT = "The center of the target, 0-1000 across the latest screenshot (0 = left edge, 1000 = right edge)"
SPOT_Y = "The center of the target, 0-1000 down the latest screenshot (0 = top, 1000 = bottom)"

TOOLS = [
    Tool(
        name="device_run",
        description=(
            "Run a shell command on the user's own computer (Linux or Mac), in their home folder. "
            "Only when they ask you to do something on their computer. Returns the output."
        ),
        parameters={"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        run=device_run,
        label=lambda args: f"Running `{args.get('command', '')[:60]}` on your computer",
        risky=True,
    ),
    Tool(
        name="device_list_files",
        description="List the files in a folder on the user's own computer.",
        parameters={"type": "object", "properties": {"path": PATH}},
        run=device_list_files,
        label=lambda args: f"Looking in {args.get('path', '~')}",
    ),
    Tool(
        name="device_read_file",
        description="Read a text file on the user's own computer.",
        parameters={"type": "object", "properties": {"path": PATH}, "required": ["path"]},
        run=device_read_file,
        label=lambda args: f"Reading {args.get('path', 'a file')}",
    ),
    Tool(
        name="device_write_file",
        description="Create or overwrite a text file on the user's own computer.",
        parameters={
            "type": "object",
            "properties": {"path": PATH, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
        run=device_write_file,
        label=lambda args: f"Writing {args.get('path', 'a file')} on your computer",
        risky=True,
    ),
    Tool(
        name="device_screenshot",
        description=(
            "See the user's screen. Use it before clicking or typing on their computer, "
            "and only when they ask you to do something there."
        ),
        parameters={"type": "object", "properties": {}},
        run=device_screenshot,
        label=lambda args: "Looking at your screen",
    ),
    Tool(
        name="device_click",
        description="Click the center of something on the user's screen. Returns a new screenshot.",
        parameters={
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": SPOT},
                "y": {"type": "integer", "description": SPOT_Y},
                "button": {"type": "string", "enum": ["left", "right"]},
                "double": {"type": "boolean", "description": "Double-click"},
            },
            "required": ["x", "y"],
        },
        run=device_click,
        before=look_first,
        label=lambda args: "Clicking on your screen",
        risky=True,
    ),
    Tool(
        name="device_type",
        description="Type text into whatever is focused on the user's screen. Returns a new screenshot.",
        parameters={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        run=device_type,
        before=look_first,
        label=lambda args: f"Typing “{args.get('text', '')[:40]}”",
        risky=True,
    ),
    Tool(
        name="device_key",
        description=(
            "Press a key or shortcut on the user's computer, e.g. 'enter', 'esc', 'ctrl+l', "
            "'cmd+space'. Returns a new screenshot."
        ),
        parameters={"type": "object", "properties": {"keys": {"type": "string"}}, "required": ["keys"]},
        run=device_key,
        before=look_first,
        label=lambda args: f"Pressing {args.get('keys', 'a key')}",
        risky=True,
    ),
    Tool(
        name="device_scroll",
        description="Scroll at a spot on the user's screen. Returns a new screenshot.",
        parameters={
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": SPOT},
                "y": {"type": "integer", "description": SPOT_Y},
                "direction": {"type": "string", "enum": ["up", "down"]},
            },
        },
        run=device_scroll,
        before=look_first,
        label=lambda args: f"Scrolling {args.get('direction', 'down')}",
    ),
]
