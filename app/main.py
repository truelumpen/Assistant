"""The web app: pages, API routes and the session cookie."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app import auth, chat, uploads, voice
from app.config import settings
from app.db import init_db
from app.plugins import routes as plugin_routes
from app.plugins import telegram

STATIC = Path(__file__).parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # The Telegram bot listens for "/start <code>" messages that link accounts.
    poller = asyncio.create_task(telegram.poll_forever()) if settings.telegram_bot_token else None
    yield
    if poller:
        poller.cancel()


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
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def revalidate_static(request: Request, call_next):
    # Browsers must check for a newer copy on every load (a cheap 304 when nothing changed),
    # so a deploy shows up at once instead of after Cloudflare's 4-hour default.
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def index(request: Request):
    if "user_id" not in request.session:
        return RedirectResponse("/login")
    return FileResponse(STATIC / "index.html")


@app.get("/login")
def login_page():
    return FileResponse(STATIC / "login.html")


@app.get("/privacy")
def privacy_page():
    return FileResponse(STATIC / "privacy.html")


@app.get("/terms")
def terms_page():
    return FileResponse(STATIC / "terms.html")


@app.get("/api/contact")
def contact():
    return {"email": settings.contact_email}


@app.get("/health")
def health():
    return {"ok": True}
