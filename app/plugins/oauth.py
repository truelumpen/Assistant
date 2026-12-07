"""Connecting an account with OAuth: the "Connect" button on a plugin card.

The flow, the same for every provider (routes in plugins/routes.py):
1. /plugins/{id}/connect sends the user to the provider's consent page, with a
   random `state` that is also kept in the user's session.
2. The provider sends the user back to /plugins/callback/{provider} with a `code`.
3. We check `state` matches (so nobody can slip their own account into someone
   else's session), swap the code for tokens, encrypt and save them.
"""

import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx
from fastapi import Request

from app.config import settings
from app.plugins import store


@dataclass(frozen=True)
class Provider:
    authorize_url: str
    token_url: str
    client_id: str
    client_secret: str
    # Extra query parameters for the consent page.
    extra: dict = field(default_factory=dict)
    # Notion wants the client id and secret as HTTP Basic auth and a JSON body;
    # the others take them as ordinary form fields.
    basic_auth_json: bool = False


def providers() -> dict[str, Provider]:
    return {
        "google": Provider(
            authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
            token_url="https://oauth2.googleapis.com/token",
            client_id=settings.google_client_id,
            client_secret=settings.google_client_secret,
            # offline + consent: Google returns a refresh token, so access lasts past one hour.
            extra={"access_type": "offline", "prompt": "consent"},
        ),
        "github": Provider(
            authorize_url="https://github.com/login/oauth/authorize",
            token_url="https://github.com/login/oauth/access_token",
            client_id=settings.github_client_id,
            client_secret=settings.github_client_secret,
        ),
        "notion": Provider(
            authorize_url="https://api.notion.com/v1/oauth/authorize",
            token_url="https://api.notion.com/v1/oauth/token",
            client_id=settings.notion_client_id,
            client_secret=settings.notion_client_secret,
            extra={"owner": "user"},
            basic_auth_json=True,
        ),
    }


def callback_url(provider: str) -> str:
    return f"{settings.base_url}/plugins/callback/{provider}"


def consent_url(provider_name: str, plugin_id: str, scopes: str, request: Request, user: dict) -> str:
    provider = providers()[provider_name]
    state = secrets.token_urlsafe(24)
    request.session["oauth"] = {"state": state, "plugin": plugin_id, "user": user["id"]}
    params = {
        "client_id": provider.client_id,
        "redirect_uri": callback_url(provider_name),
        "response_type": "code",
        "state": state,
        **provider.extra,
    }
    if scopes:
        params["scope"] = scopes
    if provider_name == "google":
        params["login_hint"] = user["email"]  # pre-selects the account they signed in with
    return f"{provider.authorize_url}?{urlencode(params)}"


async def exchange(provider_name: str, data: dict) -> dict:
    """Posts to the provider's token endpoint; returns tokens with an absolute expiry time."""
    provider = providers()[provider_name]
    async with httpx.AsyncClient(timeout=15) as client:
        if provider.basic_auth_json:
            resp = await client.post(
                provider.token_url, json=data, auth=(provider.client_id, provider.client_secret)
            )
        else:
            resp = await client.post(
                provider.token_url,
                data={**data, "client_id": provider.client_id, "client_secret": provider.client_secret},
                headers={"Accept": "application/json"},  # GitHub answers in form encoding otherwise
            )
    resp.raise_for_status()
    tokens = resp.json()
    if "error" in tokens:
        raise RuntimeError(tokens.get("error_description") or tokens["error"])
    if "expires_in" in tokens:
        tokens["expires_at"] = time.time() + tokens["expires_in"]
    return tokens


async def access_token(user_id: int, plugin_id: str, provider_name: str) -> str:
    """A working access token, refreshed first if it is about to expire.

    Raises if the plugin isn't connected; the agent shows that to the model as an error.
    """
    creds = store.credentials(user_id, plugin_id)
    if creds is None:
        raise RuntimeError("This plugin isn't connected. Ask the user to connect it in Settings › Plugins.")
    if creds.get("expires_at", float("inf")) < time.time() + 60:
        fresh = await exchange(
            provider_name, {"grant_type": "refresh_token", "refresh_token": creds["refresh_token"]}
        )
        creds = {**creds, **fresh}  # a refresh doesn't always return a new refresh token
        store.save_credentials(user_id, plugin_id, creds)
    return creds["access_token"]
