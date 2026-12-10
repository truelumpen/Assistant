"""The Plugins page API, the OAuth connect flow, and custom connectors."""

import secrets

from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.auth import current_user
from app.config import settings
from app.plugins import computer, connectors, device, oauth, store, telegram
from app.plugins.registry import PLUGINS, describe, is_enabled, status

router = APIRouter()


@router.get("/api/plugins")
def list_plugins(user: dict = Depends(current_user)):
    return {"plugins": describe(user), "connectors": connectors.list_for(user["id"])}


class Toggle(BaseModel):
    enabled: bool


@router.put("/api/plugins/{plugin_id}")
def toggle(plugin_id: str, body: Toggle, user: dict = Depends(current_user)):
    plugin = PLUGINS.get(plugin_id)
    if plugin is None or plugin.built_in:  # built-in ones are always on
        raise HTTPException(status_code=404, detail="No such plugin")
    current = status(plugin, user, store.states(user["id"]).get(plugin_id))
    if body.enabled and current == "unavailable":
        raise HTTPException(status_code=403, detail="This plugin isn't available to you.")
    if body.enabled and current == "needs_connect":
        # Switching on an unconnected plugin means connecting it first; the
        # plugin turns on by itself once the account is linked.
        if plugin.link:
            return plugin.link(user["id"])
        return {"connect_url": f"/plugins/{plugin_id}/connect"}
    store.set_enabled(user["id"], plugin_id, body.enabled)
    return {"enabled": body.enabled}


@router.delete("/api/plugins/{plugin_id}/connection")
def disconnect(plugin_id: str, user: dict = Depends(current_user)):
    if plugin_id not in PLUGINS:
        raise HTTPException(status_code=404, detail="No such plugin")
    store.disconnect(user["id"], plugin_id)
    # What was handed out before must not connect again: unused codes, queued jobs.
    if plugin_id == "device":
        device.unpair(user["id"])
    elif plugin_id == "telegram":
        device.forget_codes(telegram._codes, user["id"])
    return {"ok": True}


@router.get("/plugins/{plugin_id}/connect")
def connect(plugin_id: str, request: Request, user: dict = Depends(current_user)):
    plugin = PLUGINS.get(plugin_id)
    if plugin is None or plugin.oauth is None:
        raise HTTPException(status_code=404, detail="No such plugin")
    if status(plugin, user) == "unavailable":
        return RedirectResponse(f"/?plugin_error={plugin_id}")
    provider_name, scopes = plugin.oauth
    return RedirectResponse(oauth.consent_url(provider_name, plugin_id, scopes, request, user))


@router.get("/plugins/callback/{provider_name}")
async def callback(provider_name: str, request: Request, user: dict = Depends(current_user)):
    pending = request.session.pop("oauth", None)
    state_ok = (
        pending is not None
        and secrets.compare_digest(pending["state"], request.query_params.get("state", ""))
        and pending["user"] == user["id"]
        and provider_name in oauth.providers()
    )
    code = request.query_params.get("code")
    if not state_ok or not code:  # also the case when the user pressed "Cancel"
        return RedirectResponse("/?plugin_error=1")
    try:
        tokens = await oauth.exchange(
            provider_name,
            {"grant_type": "authorization_code", "code": code, "redirect_uri": oauth.callback_url(provider_name)},
        )
    except Exception:
        return RedirectResponse(f"/?plugin_error={pending['plugin']}")
    store.save_credentials(user["id"], pending["plugin"], tokens)
    return RedirectResponse(f"/?plugin_connected={pending['plugin']}")


# ---------- Custom connectors ----------


class NewConnector(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    url: str = Field(min_length=8, max_length=500)
    token: str | None = Field(default=None, max_length=2000)


@router.post("/api/connectors")
async def add_connector(body: NewConnector, user: dict = Depends(current_user)):
    try:
        return await connectors.add(user["id"], body.name.strip(), body.url.strip(), body.token or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception:
        raise HTTPException(status_code=400, detail="Couldn't reach an MCP server at that URL.") from None


@router.put("/api/connectors/{connector_id}")
def toggle_connector(connector_id: int, body: Toggle, user: dict = Depends(current_user)):
    if not connectors.set_enabled(user["id"], connector_id, body.enabled):
        raise HTTPException(status_code=404, detail="No such connector")
    return {"enabled": body.enabled}


@router.delete("/api/connectors/{connector_id}")
def remove_connector(connector_id: int, user: dict = Depends(current_user)):
    if not connectors.remove(user["id"], connector_id):
        raise HTTPException(status_code=404, detail="No such connector")
    return {"ok": True}


# ---------- Cloud computer: live view, take-over, wipe ----------


def computer_user(user: dict = Depends(current_user)) -> dict:
    """The user, if their Cloud computer plugin is switched on."""
    saved = store.states(user["id"]).get("computer")
    plugin = PLUGINS["computer"]
    if not (is_enabled(plugin, saved) and status(plugin, user, saved) == "ready"):
        raise HTTPException(status_code=403, detail="Switch on the Cloud computer plugin first.")
    return user


@router.get("/api/computer/view")
async def computer_view(request: Request, user: dict = Depends(computer_user)):
    """Relays the computer's screen (Server-Sent Events) for as long as the page watches."""
    upstream = await computer.open_view(user)

    async def close():
        await upstream.aclose()
        await upstream.extensions["client"].aclose()

    if upstream.status_code >= 400:
        await close()
        raise HTTPException(status_code=503, detail="The computer isn't available right now.")

    async def frames():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await close()  # runs when the viewer closes the panel or the tab

    return StreamingResponse(frames(), media_type="text/event-stream")


@router.post("/api/computer/input")
async def computer_input(request: Request, user: dict = Depends(computer_user)):
    """The user's click, scroll or key press in the live view, once they have taken over."""
    require_json(request)
    if not computer.human_input(user["id"]):
        raise HTTPException(status_code=409, detail="Press Take over first.")
    return await computer.call(user, "POST", "input", await request.json())


def require_json(request: Request) -> None:
    # JSON only: a plain form post from another site (a "simple" request, sent
    # with the cookie) must not click and type in the user's cloud browser.
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(status_code=415, detail="Send JSON")


class TakeOver(BaseModel):
    on: bool


@router.post("/api/computer/takeover")
def computer_takeover(body: TakeOver, request: Request, user: dict = Depends(computer_user)):
    """Take over / Hand back. While the user has the browser, the assistant's
    browser tools are refused (computer._drive), so it can't move the page under
    their hands; it carries on only after they hand back."""
    require_json(request)
    computer.take_over(user["id"], body.on)
    return {"taken_over": body.on}


@router.delete("/api/computer")
async def computer_wipe(user: dict = Depends(computer_user)):
    await computer.wipe(user)
    return {"ok": True}


# ---------- My computer: the bridge's side ----------

BRIDGE_SCRIPT = Path(__file__).resolve().parents[2] / "bridge" / "assistant-bridge.py"


@router.get("/bridge.py")
def bridge_script():
    """The bridge program, with this server's address filled in."""
    script = BRIDGE_SCRIPT.read_text().replace("{{SERVER}}", settings.base_url)
    return PlainTextResponse(script, media_type="text/x-python")


class Pairing(BaseModel):
    code: str = Field(max_length=40)
    name: str = Field(default="", max_length=60)


@router.post("/api/bridge/pair")
def bridge_pair(body: Pairing):
    token = device.pair(body.code, body.name or "computer")
    if token is None:
        raise HTTPException(status_code=400, detail="That code is wrong or expired. Get a new one in Settings › Plugins.")
    return {"token": token}


def bridge_owner(authorization: str = Header(default="")) -> int:
    """The user whose device token this request carries."""
    user_id = device.device_owner(authorization.removeprefix("Bearer ").strip())
    if user_id is None:
        raise HTTPException(status_code=401, detail="This computer isn't paired any more.")
    return user_id


@router.get("/api/bridge/jobs")
async def bridge_next_job(user_id: int = Depends(bridge_owner), authorization: str = Header(default="")):
    job = await device.next_job(user_id)
    # The token was checked up to 25 seconds ago, when the wait began. A computer
    # disconnected since then gets no job.
    if job and bridge_owner(authorization) != user_id:
        raise HTTPException(status_code=401, detail="This computer isn't paired any more.")
    return {"job": job}


@router.get("/api/bridge/jobs/{job_id}")
def bridge_job_wanted(job_id: str, user_id: int = Depends(bridge_owner)):
    """Asked by the bridge while a command runs: is anyone still waiting for it?"""
    return {"wanted": device.waiting_for(user_id, job_id)}


class JobResult(BaseModel):
    output: str = Field(default="", max_length=100_000)
    exit_code: int | None = None
    error: str | None = Field(default=None, max_length=2000)
    image: str | None = Field(default=None, max_length=4_000_000)  # a base64 screenshot


@router.post("/api/bridge/jobs/{job_id}")
def bridge_job_done(job_id: str, body: JobResult, user_id: int = Depends(bridge_owner)):
    if not device.finish_job(user_id, job_id, body.model_dump()):
        raise HTTPException(status_code=404, detail="No such job (it may have timed out).")
    return {"ok": True}
