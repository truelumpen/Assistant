"""Runs inside a user's cloud computer: drives its Chromium and runs shell commands.

Only the computer manager talks to this. Every request must carry this
computer's own token, so the other computers on the network can't.

The agent browses by structure, not by pixels: `snapshot` numbers every
visible button, link and field ([1], [2], ...), and actions refer to those
numbers. A small model handles that far more reliably than screen coordinates.
"""

import asyncio
import base64
import json
import os
import secrets
import signal
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright
from pydantic import BaseModel

TOKEN = os.environ["COMPUTER_TOKEN"]
PROXY = os.environ.get("PROXY_URL")  # every request leaves through the egress proxy
PROFILE = "/home/sandbox/.browser-profile"  # logins and cookies survive a restart
VIEWPORT = {"width": 1280, "height": 800}
TIMEZONE = os.environ.get("BROWSER_TIMEZONE", "America/Chicago")
TEXT_CHARS = 3_000
SHELL_CHARS = 8_000
CACHE_BYTES = 50 * 1024 * 1024

# Marks every visible, interactive element with a number and describes it in one line.
# Embedded frames big enough to hold something to use (not tracking pixels or hidden ads).
FRAMES_JS = """() => [...document.querySelectorAll('iframe, frame')].filter(f => {
    const r = f.getBoundingClientRect();
    return r.width >= 150 && r.height >= 100 && getComputedStyle(f).visibility !== 'hidden';
}).length"""

SNAPSHOT_JS = """() => {
  const selector = 'a[href], button, input:not([type=hidden]), textarea, select, summary,' +
    '[role=button], [role=link], [role=checkbox], [role=tab], [role=menuitem], [contenteditable=true],' +
    '[role=option], [role=combobox], [role=searchbox], [role=radio], [role=switch]';  // options: search suggestions
  // Element n is kept at window.__agentRefs[n]. A list, not marker attributes,
  // because pages that re-render (search suggestions, React) wipe attributes.
  const refs = window.__agentRefs = [null];
  const lines = [];
  let n = 0;
  for (const el of document.querySelectorAll(selector)) {
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    if (box.width < 2 || box.height < 2 || style.visibility === 'hidden' || style.display === 'none') continue;
    const tag = el.tagName.toLowerCase();
    const image = el.querySelector('img[alt], svg title');
    const label = (el.getAttribute('aria-label') || el.innerText || el.placeholder || el.title ||
      el.name || image?.getAttribute('alt') || image?.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
    const isField = ['input', 'textarea', 'select'].includes(tag);
    if (!label && !isField) continue;  // an unlabeled icon tells the model nothing
    refs.push(el);
    n = refs.length - 1;
    const kind = el.type && tag === 'input' ? `[${el.type}]` : '';
    const value = (tag === 'input' || tag === 'textarea') && el.value && el.type !== 'password'
      ? ` = "${el.value.slice(0, 40)}"` : '';
    const options = tag === 'select' ? ` options: ${[...el.options].map(o => o.text).slice(0, 10).join(' | ')}` : '';
    lines.push(`[${n}] ${tag}${kind} "${label}"${value}${options}`);
    if (n >= 150) break;
  }
  return lines.join('\\n');
}"""


# The text on screen right now, once the page is scrolled: the start of the page is
# what the model has already read, and "scroll down" must show it something new.
ON_SCREEN_JS = """(limit) => {
  const lines = [], height = innerHeight, range = document.createRange();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let chars = 0;
  for (let node = walker.nextNode(); node && chars < limit; node = walker.nextNode()) {
    const text = node.textContent.trim().replace(/\\s+/g, ' ');
    const el = node.parentElement;
    if (!text || !el || ['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(el.tagName)) continue;
    range.selectNodeContents(node);
    const box = range.getBoundingClientRect();
    if (box.height === 0 || box.bottom <= 0 || box.top >= height) continue;
    const style = getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none') continue;
    lines.push(text);
    chars += text.length;
  }
  // What scrolls is the window, or on some sites (LinkedIn) a panel inside the page:
  // the nearest scrolling box around whatever is in the middle of the screen.
  let box = document.scrollingElement || document.documentElement;
  for (let el = document.elementFromPoint(innerWidth / 2, height / 2); el && el !== document.body; el = el.parentElement) {
    const flow = getComputedStyle(el).overflowY;
    if ((flow === 'auto' || flow === 'scroll') && el.scrollHeight > el.clientHeight + 50 && el.clientHeight > height / 2) {
      if (el.scrollTop > box.scrollTop) box = el;
      break;
    }
  }
  const most = Math.max(0, box.scrollHeight - box.clientHeight);
  return {y: Math.round(box.scrollTop), most: Math.round(most), text: lines.join('\\n').slice(0, limit)};
}"""


class Browser:
    """One Chromium tab, shared by the agent and the user's live view."""

    def __init__(self):
        self.frame: bytes | None = None  # newest screencast frame (JPEG)
        self.version = 0
        self.changed = asyncio.Condition()
        self.crashed = False    # the tab's process died (usually out of memory)
        self.replacing = False  # a new tab being opened is ours, not a site's popup

    async def start(self):
        self.playwright = await async_playwright().start()
        # Look like the ordinary Chrome a person would use from this connection, so
        # CAPTCHAs the user solves in the live view are accepted instead of repeating:
        # full Chromium, no automation flag, no "Headless" in its name, and the
        # clock and language of the place the server's IP address is in.
        options = dict(
            channel="chromium",
            headless=True,
            viewport=VIEWPORT,
            proxy={"server": PROXY} if PROXY else None,
            # The cache is capped: the profile is kept between sessions, and without a
            # limit every page ever visited would stay on the server's disk.
            args=["--disable-blink-features=AutomationControlled", f"--disk-cache-size={CACHE_BYTES}"],
            locale="en-US",
            timezone_id=TIMEZONE,
        )
        # A computer that was stopped hard leaves Chromium's profile locks behind, and the
        # next start refuses the profile as "in use on another computer". Only one browser
        # ever runs here, so a lock found at startup is always stale.
        for lock in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            Path(PROFILE, lock).unlink(missing_ok=True)
        self.context = await self.playwright.chromium.launch_persistent_context(PROFILE, **options)
        agent = await self.context.pages[0].evaluate("navigator.userAgent") if self.context.pages else ""
        if "Headless" in agent:  # the User-Agent can only be set at launch: start again with it fixed
            await self.context.close()
            self.context = await self.playwright.chromium.launch_persistent_context(
                PROFILE, **options, user_agent=agent.replace("HeadlessChrome", "Chrome"))
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        # Links that open a new tab open in this one instead: there's only one view.
        self.context.on("page", self._on_page)
        self._watch(self.page)
        await self._start_screencast()

    def _watch(self, page):
        page.on("dialog", self._on_dialog)
        page.on("crash", lambda _: setattr(self, "crashed", True))

    def _on_page(self, page):
        # Not a coroutine on purpose: this must be decided the moment the tab appears.
        if not self.replacing:
            asyncio.ensure_future(self._adopt_popup(page))

    async def revive(self):
        """A tab that crashed, or that a page closed itself, is replaced by a new one.
        Before this, every later action failed until the user reset the computer."""
        if not (self.crashed or self.page.is_closed() or await self._dead()):
            return
        old, self.replacing = self.page, True
        try:
            self.page = await self.context.new_page()
        finally:
            self.replacing = False
        self.crashed = False
        self._watch(self.page)
        await self._start_screencast()
        if old.url.startswith("http"):
            # Back to where it was: left on a blank tab, the model took the page for empty.
            try:
                await self.page.goto(old.url, timeout=30000)
            except PlaywrightError as exc:  # the site is down, or too slow: a blank tab is still usable
                print(f"couldn't reopen {old.url}: {str(exc).splitlines()[0]}", flush=True)
        if not old.is_closed():
            # Not awaited: closing a dead tab can take forever, and nothing depends on it.
            asyncio.ensure_future(old.close())

    async def _on_dialog(self, dialog):
        """Unanswered, Playwright cancels every dialog. For "Leave this page?" that
        means staying: after one click on such a page, every later browser_open
        failed with ERR_ABORTED. Leaving and alerts are accepted; a confirm or a
        prompt is still cancelled, so the browser never agrees to "Delete this?"
        on its own."""
        if dialog.type in ("beforeunload", "alert"):
            await dialog.accept()
        else:
            await dialog.dismiss()

    async def _dead(self) -> bool:
        """Asks the tab for the simplest thing it can do. A crashed tab doesn't always
        say so: its navigations just fail with ERR_ABORTED, one after another."""
        try:
            await asyncio.wait_for(self.page.evaluate("1"), 5)
        except TimeoutError:
            return False  # busy, not dead: a page deep in its own script still gets its turn
        except Exception as exc:
            return "crash" in str(exc).lower() or "closed" in str(exc).lower()
        return False

    async def _adopt_popup(self, popup):
        try:
            await popup.wait_for_load_state()
            url = popup.url
            await popup.close()
            await self.page.goto(url)
        except PlaywrightError as exc:  # the popup closed itself, or its page wouldn't load
            print(f"popup not adopted: {str(exc).splitlines()[0]}", flush=True)

    async def _start_screencast(self):
        """Chromium pushes a JPEG whenever the page changes; we keep the newest."""
        self.cdp = await self.context.new_cdp_session(self.page)
        self.cdp.on("Page.screencastFrame", self._on_frame)
        await self.cdp.send(
            "Page.startScreencast",
            {"format": "jpeg", "quality": 60, "maxWidth": VIEWPORT["width"], "maxHeight": VIEWPORT["height"]},
        )

    async def _on_frame(self, event):
        await self.cdp.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})
        self.frame = base64.b64decode(event["data"])
        async with self.changed:
            self.version += 1
            self.changed.notify_all()

    async def snapshot(self) -> str:
        await self.page.wait_for_load_state("domcontentloaded")
        elements = await self.page.evaluate(SNAPSHOT_JS)
        seen = await self.page.evaluate(ON_SCREEN_JS, TEXT_CHARS)
        if seen["y"] > 0:
            where = "the bottom of the page" if seen["y"] >= seen["most"] - 2 else \
                f"{round(100 * seen['y'] / max(1, seen['most']))}% down the page"
            heading, text = f"Page text (on screen now, {where})", seen["text"]
        else:
            heading, text = "Page text (start)", (await self.page.inner_text("body"))[:TEXT_CHARS]
        frames = await self.page.evaluate(FRAMES_JS)
        hidden = (
            f"\n\n{frames} embedded frame(s) on this page (a player, a widget, a preview): what's inside "
            "isn't in the text or the list above. To see it, use browser_screenshot; to click in it, browser_click_at."
            if frames else ""
        )
        return (
            f"URL: {self.page.url}\nTitle: {await self.page.title()}\n\n"
            f"{heading}:\n{text}\n\nInteractive elements:\n{elements or '(none)'}{hidden}"
        )

    async def element(self, ref: int):
        """The element numbered `ref` in the latest snapshot."""
        handle = await self.page.evaluate_handle("n => (window.__agentRefs || [])[n] || null", ref)
        element = handle.as_element()
        if element is None or not await element.evaluate("el => el.isConnected"):
            raise LookupError(f"[{ref}] isn't on the page any more. Call browser_read for fresh numbers.")
        return element

    async def settle(self):
        """Gives a click or submit a moment to load whatever it triggers."""
        try:
            await self.page.wait_for_load_state("networkidle", timeout=5000)
        except PlaywrightError:
            pass  # pages that never go quiet (chat widgets, ads) are fine as they are


browser = Browser()


@asynccontextmanager
async def lifespan(app: FastAPI):
    await browser.start()
    yield
    await browser.context.close()
    await browser.playwright.stop()


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def require_token(request: Request, call_next):
    if not secrets.compare_digest(request.headers.get("X-Computer-Token", ""), TOKEN):
        return JSONResponse({"detail": "Wrong token"}, status_code=403)
    return await call_next(request)


@app.get("/health")
def health():
    return {"ok": True}


# ---------- What the agent uses ----------


class Open(BaseModel):
    url: str


class Ref(BaseModel):
    ref: int


class Type(BaseModel):
    ref: int
    text: str
    submit: bool = False


class Select(BaseModel):
    ref: int
    option: str


class Scroll(BaseModel):
    direction: str = "down"


async def act(action) -> dict:
    """Runs one browser action, then reports the page as it looks afterwards."""
    try:
        await browser.revive()
        await action()
        await browser.settle()
        try:
            text = await browser.snapshot()
        except Exception as exc:
            if "context was destroyed" not in str(exc):
                raise
            # The page navigated while being read (a late redirect): read the new one.
            await browser.page.wait_for_load_state("domcontentloaded", timeout=10000)
            await browser.settle()
            text = await browser.snapshot()
        return {"ok": True, "text": text}
    except Exception as exc:
        if "crashed" in str(exc):
            # The tab died under this action (usually out of memory). Say what happened
            # and put the page back, so the next call starts from something real.
            browser.crashed = True
            try:
                await browser.revive()
            except PlaywrightError as again:  # still reported to the model, in the reply below
                print(f"couldn't replace the crashed tab: {str(again).splitlines()[0]}", flush=True)
            return {"ok": False, "text": "Error: the browser tab crashed, so this didn't happen. The page was "
                                         f"opened again ({browser.page.url}): call browser_read, then retry once."}
        # Playwright errors carry a long call log; the first line is what matters.
        return {"ok": False, "text": f"Error: {str(exc).splitlines()[0]}"}


@app.post("/browser/open")
async def open_url(body: Open):
    url = body.url if "://" in body.url else f"https://{body.url}"
    return await act(lambda: browser.page.goto(url, timeout=30000))


@app.get("/browser/snapshot")
async def snapshot():
    await browser.revive()
    return {"ok": True, "text": await browser.snapshot()}


class Pointer(BaseModel):
    x: float  # 0..1000 across the screenshot
    y: float  # 0..1000 down it
    double: bool = False


class Keys(BaseModel):
    text: str = ""  # typed where the cursor is
    key: str = ""   # or one key, e.g. "Enter", "Tab", "Escape"


async def shown(result: dict) -> dict:
    """An action's result plus a screenshot: after a click by position, the model
    checks what happened by looking, as it chose the spot by looking."""
    if result["ok"]:
        image = await browser.page.screenshot(type="jpeg", quality=75)
        result["image"] = base64.b64encode(image).decode()
    return result


@app.post("/browser/mouse")
async def mouse_click(body: Pointer):
    """A click by position, for what the numbered elements miss: things inside
    embedded frames (players, widgets, CAPTCHAs) or drawn on a canvas."""
    x = max(0, min(1000, body.x)) / 1000 * VIEWPORT["width"]
    y = max(0, min(1000, body.y)) / 1000 * VIEWPORT["height"]

    async def run():
        mouse = browser.page.mouse
        await mouse.move(x, y, steps=12)  # glide there, as a hand would
        await mouse.click(x, y, click_count=2 if body.double else 1, delay=60)
        await asyncio.sleep(0.5)  # unlike an element click, a mouse click doesn't wait for the page it opens
    return await shown(await act(run))


@app.post("/browser/keys")
async def keys(body: Keys):
    """Typing where the cursor is, e.g. into a field inside a frame after clicking it."""
    async def run():
        if body.text:
            await browser.page.keyboard.type(body.text, delay=20)
        if body.key:
            await browser.page.keyboard.press(body.key)
    return await shown(await act(run))


@app.get("/browser/screenshot")
async def screenshot():
    """What the browser shows right now, as a JPEG: for the user, and for the model to look at."""
    await browser.revive()
    image = await browser.page.screenshot(type="jpeg", quality=75)
    return {"ok": True, "text": f"URL: {browser.page.url}", "image": base64.b64encode(image).decode()}


@app.post("/browser/click")
async def click(body: Ref):
    return await act(lambda: click_ref(body.ref))


async def click_ref(ref: int):
    await (await browser.element(ref)).click(timeout=10000)


@app.post("/browser/type")
async def type_text(body: Type):
    async def run():
        field = await browser.element(body.ref)
        # Key by key, not fill(): many search boxes only show their suggestions on key presses.
        await field.fill("", timeout=10000)
        await field.type(body.text, delay=20)
        if body.submit:
            await field.press("Enter")
        else:
            await asyncio.sleep(0.8)  # time for suggestions to appear in the page that's returned
    return await act(run)


@app.post("/browser/select")
async def select(body: Select):
    async def run():
        await (await browser.element(body.ref)).select_option(label=body.option, timeout=10000)
    return await act(run)


@app.post("/browser/scroll")
async def scroll(body: Scroll):
    # Under half a screen per scroll: at 600 the page jumped too far for someone
    # watching to follow.
    distance = -300 if body.direction == "up" else 300

    async def run():
        # From the middle of the page: a wheel turned at the corner, where the pointer
        # starts, did nothing the first time. Then a moment for the page to move.
        await browser.page.mouse.move(VIEWPORT["width"] / 2, VIEWPORT["height"] / 2)
        await browser.page.mouse.wheel(0, distance)
        await asyncio.sleep(0.4)
    return await act(run)


@app.post("/browser/back")
async def back():
    return await act(lambda: browser.page.go_back())


class Command(BaseModel):
    command: str
    timeout: int = 60


@app.post("/shell")
async def shell(body: Command):
    proc = await asyncio.create_subprocess_exec(
        "bash", "-lc", body.command,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd="/home/sandbox",
        start_new_session=True,  # its own process group, so a timeout can stop all of it
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=min(body.timeout, 300))
    except TimeoutError:
        # The whole group, not only bash: whatever it started (a server, a download)
        # would otherwise run on, holding memory until the computer is reset.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()
        return {"exit_code": None, "output": f"Stopped after {body.timeout}s without finishing."}
    text = out.decode("utf-8", errors="replace")
    if len(text) > SHELL_CHARS:
        text = text[:SHELL_CHARS // 2] + "\n[... output cut ...]\n" + text[-SHELL_CHARS // 2:]
    return {"exit_code": proc.returncode, "output": text}


# ---------- What the user's live view uses ----------


@app.get("/view")
async def view():
    """Server-Sent Events: a JSON {url, frame} each time the screen changes."""

    async def frames():
        seen = -1
        while True:
            async with browser.changed:
                await browser.changed.wait_for(lambda seen=seen: browser.frame and browser.version != seen)
                seen = browser.version
            payload = {"url": browser.page.url, "frame": base64.b64encode(browser.frame).decode()}
            yield f"data: {json.dumps(payload)}\n\n"

    return StreamingResponse(frames(), media_type="text/event-stream")


class Input(BaseModel):
    kind: str  # "click", "scroll", "key" or "text"
    x: float = 0  # 0..1, a fraction of the width, so any screen size maps correctly
    y: float = 0
    dy: float = 0
    key: str = ""
    text: str = ""


@app.post("/input")
async def user_input(body: Input):
    """The user taking over: their clicks and keys go to the same tab the agent uses."""
    await browser.revive()
    mouse, keyboard = browser.page.mouse, browser.page.keyboard
    if body.kind == "click":
        # Glide there, then click: a pointer that jumps straight onto a CAPTCHA's
        # checkbox looks like a bot, and the CAPTCHA asks again.
        await mouse.move(body.x * VIEWPORT["width"], body.y * VIEWPORT["height"], steps=12)
        await mouse.click(body.x * VIEWPORT["width"], body.y * VIEWPORT["height"], delay=60)
    elif body.kind == "scroll":
        await mouse.move(body.x * VIEWPORT["width"], body.y * VIEWPORT["height"])
        await mouse.wheel(0, body.dy)
    elif body.kind == "key":
        await keyboard.press(body.key)
    elif body.kind == "text":
        await keyboard.type(body.text)
    return {"ok": True}
