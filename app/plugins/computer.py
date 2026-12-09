"""The cloud computer: a private browser and terminal the assistant uses for the user.

The computer itself runs in its own container (sandbox/computer), started by the
computer manager (sandbox/manager). This module is the app's side: the tools the
model calls, and the live view and take-over routes the chat page uses.
"""

import time

import httpx

from app.config import settings
from app.plugins.device import SPOT, SPOT_Y, spot
from app.tools.base import Seen, Tool


def _url(user_id: int, path: str) -> str:
    return f"{settings.computer_manager_url}/computers/{user_id}/{path}"


async def call(user: dict, method: str, path: str, body: dict | None = None) -> dict:
    # A cold start (container + Chromium) takes a few seconds; page loads up to 30.
    async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=90)) as client:
        resp = await client.request(
            method, _url(user["id"], path), json=body, headers={"X-Manager-Token": settings.manager_token}
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"The computer isn't available right now ({resp.status_code}).")
    return resp.json()


async def _browser(user: dict, path: str, body: dict | None = None) -> str:
    result = await call(user, "POST" if body is not None else "GET", f"browser/{path}", body)
    if not result["ok"]:
        raise RuntimeError(result["text"].removeprefix("Error: "))  # the agent adds its own "Error:"
    return result["text"]


async def browser_open(user: dict, url: str) -> str:
    return await _browser(user, "open", {"url": url})


async def browser_read(user: dict) -> str:
    return await _browser(user, "snapshot")


async def browser_screenshot(user: dict) -> Seen:
    result = await call(user, "GET", "browser/screenshot")
    _last_look[user["id"]] = time.time()
    return Seen(f"Here is the browser now. {result['text']}", [result["image"]])


# ---------- The pointer: clicks by position on a screenshot ----------

LOOK_FRESH = 120  # seconds a screenshot counts as "what the page shows now"
_last_look: dict[int, float] = {}  # user id -> when the model last saw the browser


async def _pointer(user: dict, path: str, body: dict) -> Seen:
    result = await call(user, "POST", f"browser/{path}", body)
    if not result.get("image"):
        return Seen(result["text"])
    _last_look[user["id"]] = time.time()  # every pointer action replies with a fresh screenshot
    # The page's text is in the screenshot: only its address, to keep the context small.
    return Seen(f"Done. Here is the page now. {result['text'].splitlines()[0]}", [result["image"]])


async def look_first(user: dict, args: dict) -> Seen | None:
    """A position only means something on a screenshot the model has just seen.
    If it hasn't looked lately, it gets one instead of a blind click."""
    if time.time() - _last_look.get(user["id"], 0) <= LOOK_FRESH:
        return None
    shot = await browser_screenshot(user)
    return Seen(
        "Nothing was clicked yet: you hadn't seen the page. Here it is now. "
        "Call the tool again with a position taken from this screenshot.",
        shot.images,
    )


async def browser_click_at(user: dict, x, y, double: bool = False) -> Seen:
    return await _pointer(user, "mouse", {"x": spot(x), "y": spot(y), "double": bool(double)})


async def browser_press(user: dict, text: str = "", key: str = "") -> Seen:
    return await _pointer(user, "keys", {"text": text, "key": key})


async def browser_click(user: dict, ref: int) -> str:
    return await _browser(user, "click", {"ref": ref})


async def browser_type(user: dict, ref: int, text: str, submit: bool = False) -> str:
    return await _browser(user, "type", {"ref": ref, "text": text, "submit": submit})


async def browser_select(user: dict, ref: int, option: str) -> str:
    return await _browser(user, "select", {"ref": ref, "option": option})


async def browser_scroll(user: dict, direction: str = "down") -> str:
    return await _browser(user, "scroll", {"direction": direction})


async def browser_back(user: dict) -> str:
    return await _browser(user, "back", {})


async def run_command(user: dict, command: str) -> str:
    result = await call(user, "POST", "shell", {"command": command})
    return f"Exit code: {result['exit_code']}\n{result['output']}"


REF = {"type": "integer", "description": "The element's number from the page listing, e.g. 12 for [12]"}

TOOLS = [
    Tool(
        name="browser_open",
        description=(
            "Open a web page in your cloud computer's browser, which the user can watch live. "
            "Returns the page text and its interactive elements, numbered [1], [2], ... "
            "Use this (rather than open_page) to interact with sites: logins, forms, buttons."
        ),
        parameters={"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        run=browser_open,
        label=lambda args: f"Opening {args.get('url', 'a page')}",
        shows_computer=True,
    ),
    Tool(
        name="browser_read",
        description="Read the browser's current page again: text and numbered interactive elements.",
        parameters={"type": "object", "properties": {}},
        run=browser_read,
        label=lambda args: "Looking at the page",
        shows_computer=True,
    ),
    Tool(
        name="browser_screenshot",
        description=(
            "Look at the browser: for what the page text misses (pictures, layout, embedded frames) "
            "and before browser_click_at. Only you see it; the user watches the browser live."
        ),
        parameters={"type": "object", "properties": {}},
        run=browser_screenshot,
        label=lambda args: "Taking a screenshot",
        shows_computer=True,
    ),
    Tool(
        name="browser_click",
        description=(
            "Click an element by its number. Returns the page afterwards. "
            "Ask the user first before buying anything or submitting their personal details."
        ),
        parameters={"type": "object", "properties": {"ref": REF}, "required": ["ref"]},
        run=browser_click,
        label=lambda args: f"Clicking [{args.get('ref', '?')}]",
        shows_computer=True,
    ),
    Tool(
        name="browser_click_at",
        description=(
            "Click by position, with the mouse, like a person. For what isn't in the numbered "
            "elements (inside an embedded player, a widget or a CAPTCHA): look with browser_screenshot, "
            "then click the spot. Returns a new screenshot."
        ),
        parameters={
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": SPOT},
                "y": {"type": "integer", "description": SPOT_Y},
                "double": {"type": "boolean", "description": "Double-click"},
            },
            "required": ["x", "y"],
        },
        run=browser_click_at,
        before=look_first,
        label=lambda args: "Clicking with the mouse",
        shows_computer=True,
    ),
    Tool(
        name="browser_press",
        description=(
            "Type text, or press one key (Enter, Tab, Escape, ArrowDown...), wherever the cursor is: "
            "e.g. after browser_click_at on a field. Returns a new screenshot."
        ),
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}, "key": {"type": "string"}},
        },
        run=browser_press,
        label=lambda args: f"Typing “{args.get('text', '')[:40]}”" if args.get("text") else f"Pressing {args.get('key', '')}",
        shows_computer=True,
    ),
    Tool(
        name="browser_type",
        description=(
            "Type text into a field by its number. Set submit to press Enter afterwards. "
            "Returns the page; if suggestions appeared under the field, click the right one."
        ),
        parameters={
            "type": "object",
            "properties": {"ref": REF, "text": {"type": "string"}, "submit": {"type": "boolean"}},
            "required": ["ref", "text"],
        },
        run=browser_type,
        label=lambda args: f"Typing into [{args.get('ref', '?')}]",
        shows_computer=True,
    ),
    Tool(
        name="browser_select",
        description="Choose an option in a dropdown by its number and the option's visible text.",
        parameters={
            "type": "object",
            "properties": {"ref": REF, "option": {"type": "string"}},
            "required": ["ref", "option"],
        },
        run=browser_select,
        label=lambda args: f"Choosing “{args.get('option', '')}”",
        shows_computer=True,
    ),
    Tool(
        name="browser_scroll",
        description="Scroll the page up or down to see more.",
        parameters={"type": "object", "properties": {"direction": {"type": "string", "enum": ["up", "down"]}}},
        run=browser_scroll,
        label=lambda args: f"Scrolling {args.get('direction', 'down')}",
        shows_computer=True,
    ),
    Tool(
        name="browser_back",
        description="Go back to the previous page.",
        parameters={"type": "object", "properties": {}},
        run=browser_back,
        label=lambda args: "Going back",
        shows_computer=True,
    ),
    Tool(
        name="run_command",
        description=(
            "Run a bash command in your cloud computer (Debian, Python 3.12, curl, git; "
            "home folder kept between sessions). Returns its output."
        ),
        parameters={"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        run=run_command,
        label=lambda args: f"Running `{args.get('command', '')[:60]}`",
    ),
]


# ---------- Live view, take-over and wiping (routes in plugins/routes.py) ----------


async def open_view(user: dict) -> httpx.Response:
    """Opens the stream of screen frames. The caller must close the response."""
    client = httpx.AsyncClient(timeout=httpx.Timeout(10, read=None))
    request = client.build_request("GET", _url(user["id"], "view"), headers={"X-Manager-Token": settings.manager_token})
    response = await client.send(request, stream=True)
    response.extensions["client"] = client  # closed together with the response
    return response


async def wipe(user: dict) -> None:
    """Deletes the computer and everything saved in it: logins, cookies, files."""
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.delete(
            f"{settings.computer_manager_url}/computers/{user['id']}",
            headers={"X-Manager-Token": settings.manager_token},
        )
        response.raise_for_status()
