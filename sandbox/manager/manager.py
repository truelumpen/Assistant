"""The computer manager: the only part of Assistant allowed to control Docker.

It does four things, for the app only (a shared token proves it's the app):
- starts a user's computer on demand, always from one fixed image with hard limits;
- relays the app's requests to that computer, which sits on an internal network;
- stops computers that have been idle a while, and the oldest if too many run;
- stops a computer whose saved home folder has grown past its limit, until it's reset.

Keeping Docker access here, behind this small API, means that even a
compromised app can only ask for "user N's computer", never for arbitrary
containers, mounts or privileges.
"""

import asyncio
import hashlib
import hmac
import os
import secrets
import time
from contextlib import asynccontextmanager

import docker
import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

TOKEN = os.environ["MANAGER_TOKEN"]
IMAGE = os.environ.get("COMPUTER_IMAGE", "assistant-computer")
NETWORK = os.environ["COMPUTER_NETWORK"]  # the internal network the computers live on
PROXY_URL = os.environ["PROXY_URL"]
# The browser's clock matches where the server's IP address is (see the computer's daemon).
BROWSER_TIMEZONE = os.environ.get("BROWSER_TIMEZONE", "America/Chicago")
MAX_RUNNING = int(os.environ.get("MAX_COMPUTERS", "3"))
# Measured: at 1g the kernel killed the tab on LinkedIn 20 times in one chat (a profile
# page plus the browser itself passes 1 GB). 3 computers at 3g fit the server's 16 GB.
MEMORY = os.environ.get("COMPUTER_MEMORY", "3g")
IDLE_SECONDS = int(os.environ.get("IDLE_SECONDS", "900"))
# Memory and CPU are limited by the kernel; the home folder is a plain Docker volume,
# which has no size limit of its own (that needs a filesystem with quotas). So its
# size is measured every CHECK_SECONDS, and a computer over the limit is stopped
# and not started again until the user resets it. A fast writer can overshoot by
# what it writes between two checks: this bounds the damage, it is not a quota.
DISK_LIMIT = int(os.environ.get("COMPUTER_DISK_MB", "2048")) * 1024 * 1024
CHECK_SECONDS = int(os.environ.get("CHECK_SECONDS", "30"))

LABEL = "assistant.computer"
client = docker.from_env()
last_used: dict[int, float] = {}
full: set[int] = set()  # users whose home folder is over DISK_LIMIT
start_lock = asyncio.Lock()  # one start at a time, so the MAX_RUNNING check holds


def name(user_id: int) -> str:
    return f"assistant-computer-{user_id}"


def volume(user_id: int) -> str:
    return f"assistant-computer-home-{user_id}"


def computer_token(user_id: int) -> str:
    """Each computer only obeys its own token. Computers share a network, so
    without this one user's computer could send commands to another's.
    Derived from our secret, so it survives a manager restart with no state."""
    return hmac.new(TOKEN.encode(), f"computer-{user_id}".encode(), hashlib.sha256).hexdigest()


VOLUME_PREFIX = "assistant-computer-home-"


def home_sizes() -> dict[int, int]:
    """Bytes in each user's home folder, measured by Docker itself from outside the
    computer: nothing a command does inside (hidden or unreadable folders) changes the count."""
    sizes = {}
    for v in client.df().get("Volumes") or []:
        name, size = v.get("Name", ""), (v.get("UsageData") or {}).get("Size", -1)
        if name.startswith(VOLUME_PREFIX) and name.removeprefix(VOLUME_PREFIX).isdigit() and size >= 0:
            sizes[int(name.removeprefix(VOLUME_PREFIX))] = size
    return sizes


def check_disks() -> None:
    """Marks the computers over their disk limit and stops them."""
    sizes = home_sizes()
    full.clear()
    full.update(user_id for user_id, size in sizes.items() if size > DISK_LIMIT)
    for c in running():
        if int(c.labels[LABEL]) in full:
            c.stop(timeout=5)


def running() -> list:
    return client.containers.list(filters={"label": LABEL, "status": "running"})


def launch(user_id: int) -> None:
    """Starts the user's computer. Every limit lives here, in one place."""
    try:
        client.containers.get(name(user_id)).remove(force=True)  # a stopped leftover
    except docker.errors.NotFound:
        pass
    client.containers.run(
        IMAGE,
        name=name(user_id),
        detach=True,
        labels={LABEL: str(user_id)},
        network=NETWORK,                    # internal: its only way out is the proxy
        environment={
            "COMPUTER_TOKEN": computer_token(user_id),
            "BROWSER_TIMEZONE": BROWSER_TIMEZONE,
            "PROXY_URL": PROXY_URL,
            "HTTP_PROXY": PROXY_URL, "HTTPS_PROXY": PROXY_URL,
            "http_proxy": PROXY_URL, "https_proxy": PROXY_URL,
        },
        volumes={volume(user_id): {"bind": "/home/sandbox", "mode": "rw"}},
        user="sandbox",
        init=True,                          # reaps what a stopped command leaves behind (zombies count as pids)
        read_only=True,                     # the system files can't be changed...
        tmpfs={"/tmp": "size=256m"},        # ...only /tmp and the user's home
        shm_size="512m",                    # Chromium needs shared memory
        mem_limit=MEMORY,
        memswap_limit=MEMORY,               # no swap on top: a runaway page is stopped, not left to thrash the disk
        nano_cpus=1_000_000_000,            # one CPU
        pids_limit=512,                     # no fork bombs
        cap_drop=["ALL"],
        security_opt=["no-new-privileges"],
    )


async def wait_until_up(user_id: int) -> None:
    async with httpx.AsyncClient(timeout=2) as http:
        for _ in range(60):
            try:
                health = await http.get(
                    f"http://{name(user_id)}:8000/health", headers={"X-Computer-Token": computer_token(user_id)}
                )
                if health.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
    raise HTTPException(status_code=503, detail="The computer didn't start in time.")


async def ensure(user_id: int) -> None:
    """Makes sure the user's computer is running, making room if needed."""
    if user_id in full:
        raise HTTPException(status_code=507, detail="This computer's disk is full. Reset it to use it again.")
    last_used[user_id] = time.time()
    async with start_lock:
        if any(c.name == name(user_id) for c in running()):
            return
        others = running()
        if len(others) >= MAX_RUNNING:
            # Stop whichever computer has gone unused the longest.
            oldest = min(others, key=lambda c: last_used.get(int(c.labels[LABEL]), 0))
            await asyncio.to_thread(oldest.stop, timeout=5)
        await asyncio.to_thread(launch, user_id)
    await wait_until_up(user_id)


async def reap_idle() -> None:
    while True:
        try:
            await asyncio.to_thread(check_disks)
            for c in await asyncio.to_thread(running):
                if time.time() - last_used.get(int(c.labels[LABEL]), 0) > IDLE_SECONDS:
                    await asyncio.to_thread(c.stop, timeout=5)
        except Exception as exc:  # Docker hiccups must not end the loop that enforces the limits
            print(f"reaper: {exc!r}", flush=True)
        await asyncio.sleep(CHECK_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    reaper = asyncio.create_task(reap_idle())
    yield
    reaper.cancel()


app = FastAPI(lifespan=lifespan)


def check_token(x_manager_token: str = Header()):
    if not secrets.compare_digest(x_manager_token, TOKEN):
        raise HTTPException(status_code=403, detail="Wrong token")


@app.get("/health")
def health():
    return {"ok": True, "running": len(running())}


@app.api_route("/computers/{user_id}/{path:path}", methods=["GET", "POST"], dependencies=[Depends(check_token)])
async def relay(user_id: int, path: str, request: Request):
    """Starts the computer if needed, then forwards the request to it, streaming the answer."""
    await ensure(user_id)
    http = httpx.AsyncClient(timeout=httpx.Timeout(10, read=None))
    upstream = await http.send(
        http.build_request(
            request.method,
            f"http://{name(user_id)}:8000/{path}",
            content=await request.body(),
            headers={
                "content-type": request.headers.get("content-type", "application/json"),
                "X-Computer-Token": computer_token(user_id),
            },
        ),
        stream=True,
    )

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                last_used[user_id] = time.time()  # a watched live view counts as use
                yield chunk
        finally:
            await upstream.aclose()
            await http.aclose()

    return StreamingResponse(
        body(), status_code=upstream.status_code, media_type=upstream.headers.get("content-type")
    )


@app.delete("/computers/{user_id}", dependencies=[Depends(check_token)])
async def wipe(user_id: int):
    """Deletes the computer and its saved home folder: logins, cookies, files."""
    try:
        await asyncio.to_thread(client.containers.get(name(user_id)).remove, force=True)
    except docker.errors.NotFound:
        pass
    try:
        await asyncio.to_thread(client.volumes.get(volume(user_id)).remove, force=True)
    except docker.errors.NotFound:
        pass
    last_used.pop(user_id, None)
    full.discard(user_id)
    return Response(status_code=204)
