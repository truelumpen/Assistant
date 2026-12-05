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
import secrets
import time
from dataclasses import dataclass, field

from app.config import settings
from app.plugins import store
from app.tools.base import Tool

PLUGIN_ID = "device"
PAIR_TTL = 600     # seconds a pairing code stays valid
POLL_WAIT = 25     # how long one "anything for me?" request waits
ONLINE_GRACE = 40  # a bridge that asked this recently counts as connected

_codes: dict[str, tuple[int, float]] = {}  # pairing code -> (user id, expiry time)


# ---------- Pairing ----------


def pair_command(user_id: int) -> str:
    code = secrets.token_urlsafe(9)
    _codes[code] = (user_id, time.time() + PAIR_TTL)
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


async def next_job(user_id: int) -> dict | None:
    """Called by the bridge's long poll: a job, or None after POLL_WAIT seconds."""
    link = _links.setdefault(user_id, Link())
    link.last_seen = time.time()
    try:
        return await asyncio.wait_for(link.jobs.get(), POLL_WAIT)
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


async def run_job(user: dict, job: dict, timeout: float = 150) -> dict:
    if not is_online(user["id"]):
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


PATH = {"type": "string", "description": "A path on the user's computer; ~ is their home folder"}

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
]
