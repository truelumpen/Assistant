"""Every plugin, and which tools a given user's assistant may use right now.

A plugin's status for a user is one of:
- "unavailable": this server has no keys for it (e.g. no GitHub app set up)
- "invite_only": the user isn't on its allow-list (Gmail, see config)
- "needs_connect": it needs an account and the user hasn't connected one
- "ready": usable; its tools reach the model whenever the user has it switched on
"""

from collections.abc import Callable
from dataclasses import dataclass

from app.config import settings
from app.plugins import computer, connectors, github, google, notion, store, telegram
from app.tools import memory, web
from app.tools.base import Tool


@dataclass(frozen=True)
class Plugin:
    id: str
    name: str
    description: str
    tools: list[Tool]
    default_on: bool = False
    # (provider, scopes) for plugins connected with OAuth.
    oauth: tuple[str, str] | None = None
    # Plugins connected some other way (Telegram's bot link).
    linked: bool = False
    configured: Callable[[], bool] = lambda: True
    allowed: Callable[[dict], bool] = lambda user: True

    @property
    def needs_account(self) -> bool:
        return self.oauth is not None or self.linked


def _gmail_allowed(user: dict) -> bool:
    invited = {e.strip().lower() for e in settings.gmail_test_users.split(",") if e.strip()}
    return user["email"].lower() in invited


PLUGINS: dict[str, Plugin] = {
    p.id: p
    for p in [
        Plugin(
            id="web",
            name="Web search",
            description="Search the web and read pages, for anything current.",
            tools=web.TOOLS,
            default_on=True,
        ),
        Plugin(
            id="memory",
            name="Memory",
            description="Remembers what you tell it about yourself, across chats.",
            tools=memory.TOOLS,
            default_on=True,
        ),
        Plugin(
            id="computer",
            name="Cloud computer",
            description="A private browser and terminal it uses for you. Watch it live, or take over.",
            tools=computer.TOOLS,
            configured=lambda: bool(settings.computer_manager_url),
        ),
        Plugin(
            id="google_calendar",
            name="Google Calendar",
            description="See your schedule, and add or remove events.",
            tools=google.CALENDAR_TOOLS,
            oauth=("google", "https://www.googleapis.com/auth/calendar.events "
                             "https://www.googleapis.com/auth/calendar.readonly"),
            configured=lambda: bool(settings.google_client_id),
        ),
        Plugin(
            id="gmail",
            name="Gmail",
            description="Search and read your email, and send messages.",
            tools=google.GMAIL_TOOLS,
            oauth=("google", "https://www.googleapis.com/auth/gmail.readonly "
                             "https://www.googleapis.com/auth/gmail.send"),
            configured=lambda: bool(settings.google_client_id),
            allowed=_gmail_allowed,
        ),
        Plugin(
            id="github",
            name="GitHub",
            description="Your repositories, issues and files, and opening new issues.",
            tools=github.TOOLS,
            oauth=("github", "repo"),
            configured=lambda: bool(settings.github_client_id),
        ),
        Plugin(
            id="notion",
            name="Notion",
            description="Search, read and create pages you share with Assistant.",
            tools=notion.TOOLS,
            oauth=("notion", ""),
            configured=lambda: bool(settings.notion_client_id),
        ),
        Plugin(
            id="telegram",
            name="Telegram",
            description="Lets Assistant message you on Telegram when you ask it to.",
            tools=telegram.TOOLS,
            linked=True,
            configured=lambda: bool(settings.telegram_bot_token),
        ),
    ]
}


def status(plugin: Plugin, user: dict, saved: dict | None = None) -> str:
    if not plugin.configured():
        return "unavailable"
    if not plugin.allowed(user):
        return "invite_only"
    if plugin.needs_account and not (saved and saved["connected"]):
        return "needs_connect"
    return "ready"


def is_enabled(plugin: Plugin, saved: dict | None) -> bool:
    return saved["enabled"] if saved else plugin.default_on


def describe(user: dict) -> list[dict]:
    """What the Plugins page shows."""
    saved = store.states(user["id"])
    return [
        {
            "id": p.id,
            "name": p.name,
            "description": p.description,
            "status": status(p, user, saved.get(p.id)),
            "enabled": is_enabled(p, saved.get(p.id)),
            "needs_account": p.needs_account,
        }
        for p in PLUGINS.values()
    ]


def tools_for(user: dict) -> dict[str, Tool]:
    """The tools this user's assistant can call: switched-on, ready plugins plus their connectors."""
    saved = store.states(user["id"])
    tools = [
        tool
        for p in PLUGINS.values()
        if is_enabled(p, saved.get(p.id)) and status(p, user, saved.get(p.id)) == "ready"
        for tool in p.tools
    ]
    tools += connectors.tools_for(user["id"])
    return {t.name: t for t in tools}
