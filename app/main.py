"""The web app: pages, API routes and the session cookie."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app import auth, chat, uploads, voice
from app.config import settings
from app.db import init_db

STATIC = Path(__file__).parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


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
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index(request: Request):
    if "user_id" not in request.session:
        return RedirectResponse("/login")
    return FileResponse(STATIC / "index.html")


@app.get("/login")
def login_page():
    return FileResponse(STATIC / "login.html")


@app.get("/health")
def health():
    return {"ok": True}
