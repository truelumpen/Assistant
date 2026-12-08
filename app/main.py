"""The web app: pages, API routes and the session cookie."""

import asyncio
import hashlib
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app import auth, chat, scheduler, uploads, voice
from app.config import settings
from app.db import init_db
from app.plugins import routes as plugin_routes
from app.plugins import telegram

STATIC = Path(__file__).parent.parent / "static"
# A fingerprint of every static file. Pages load them from /static/<VERSION>/..., so a
# deploy changes every address and browsers can't run yesterday's script from their cache
# (Cloudflare tells them to keep static files for 4 hours, whatever we send).
VERSION = hashlib.sha256(
    b"".join(p.read_bytes() for p in sorted(STATIC.rglob("*")) if p.is_file())
).hexdigest()[:10]


CSP = ("img-src 'self' data: blob: https://*.googleusercontent.com; "
       "frame-src https://www.google.com; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")


def page(name: str) -> HTMLResponse:
    html = (STATIC / name).read_text().replace('"/static/', f'"/static/{VERSION}/')
    # Images only from here or Google profile pictures, so a reply can't load an
    # address with private data in it (see messages.js); frames only Google Maps;
    # and no other site may show these pages inside a frame of its own, where a
    # click on "Allow" could be steered (clickjacking).
    return HTMLResponse(html, headers={"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff"})


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # The Telegram bot listens for "/start <code>" messages that link accounts.
    poller = asyncio.create_task(telegram.poll_forever()) if settings.telegram_bot_token else None
    # Scheduled tasks; tests and evals run without it (SCHEDULER=false).
    runner = asyncio.create_task(scheduler.run_forever()) if settings.scheduler else None
    yield
    for task in (poller, runner):
        if task:
            task.cancel()


app = FastAPI(title="Assistant", lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    max_age=60 * 60 * 24 * 30,  # stay logged in for 30 days
    same_site="lax",  # lax, not strict: the cookie must survive the redirect back from Google
    https_only=settings.base_url.startswith("https"),
)
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(uploads.router)
app.include_router(voice.router)
app.include_router(plugin_routes.router)
# Relative imports inside the scripts stay under the same versioned folder.
app.mount(f"/static/{VERSION}", StaticFiles(directory=STATIC), name="versioned")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index(request: Request):
    if "user_id" not in request.session:
        return RedirectResponse("/login")
    return page("index.html")


@app.get("/login")
def login_page():
    return page("login.html")


@app.get("/privacy")
def privacy_page():
    return page("privacy.html")


@app.get("/terms")
def terms_page():
    return page("terms.html")


@app.get("/api/contact")
def contact():
    return {"email": settings.contact_email}


@app.get("/health")
def health():
    return {"ok": True}
