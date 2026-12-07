"""Google sign-in. A signed session cookie remembers who is logged in."""

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.config import settings
from app.db import get_db

oauth = OAuth()
oauth.register(
    name="google",
    client_id=settings.google_client_id,
    client_secret=settings.google_client_secret,
    # Google publishes its endpoints here; authlib reads them on first use.
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": "openid email profile"},
)

router = APIRouter()


@router.get("/auth/login")
async def login(request: Request):
    # Built from base_url, not from the request: behind Cloudflare Tunnel the
    # app sees plain http, but Google must redirect back to the public https URL.
    redirect_uri = f"{settings.base_url}/auth/callback"
    return await oauth.google.authorize_redirect(request, redirect_uri)


@router.get("/auth/callback")
async def callback(request: Request):
    try:
        token = await oauth.google.authorize_access_token(request)
    except OAuthError:
        return RedirectResponse("/login?error=1")

    info = token["userinfo"]
    with get_db() as db:
        # Insert on first login; refresh name/picture on every later one.
        user_id = db.execute(
            """INSERT INTO users (google_sub, email, name, picture) VALUES (?, ?, ?, ?)
               ON CONFLICT (google_sub) DO UPDATE
               SET email = excluded.email, name = excluded.name, picture = excluded.picture
               RETURNING id""",
            (info["sub"], info["email"], info.get("name", info["email"]), info.get("picture")),
        ).fetchone()["id"]

    request.session["user_id"] = user_id
    return RedirectResponse("/")


@router.post("/auth/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


def load_user(user_id: int) -> dict | None:
    """The user as the rest of the app sees them, or None if there's no such user."""
    with get_db() as db:
        row = db.execute(
            "SELECT id, email, name, picture, full_access, default_prompt, timezone "
            "FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return dict(row) if row else None


def current_user(request: Request) -> dict:
    """FastAPI dependency: the logged-in user, or 401."""
    user_id = request.session.get("user_id")
    if user_id is not None and (user := load_user(user_id)):
        return user
    raise HTTPException(status_code=401, detail="Not logged in")
