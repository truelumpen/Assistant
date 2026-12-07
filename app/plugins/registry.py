"""Every plugin, and which tools a given user's assistant may use right now.

A plugin's status for a user is one of:
- "unavailable": this server has no keys for it (e.g. no GitHub app set up), or it's unlisted
- "needs_connect": it needs an account and the user hasn't connected one
- "ready": usable; its tools reach the model whenever the user has it switched on
"""

from collections.abc import Callable
from dataclasses import dataclass, replace

from app.config import settings
from app.plugins import computer, connectors, device, github, google, maps, notion, store, telegram
from app.tools import memory, tasks, web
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
    # Plugins connected some other way: given the user id, what the page needs
    # to start it (Telegram: a bot link to open; My computer: a command to run).
    link: Callable[[int], dict] | None = None
    configured: Callable[[], bool] = lambda: True
    # A live status line for the card, once connected (e.g. "Bridge running").
    detail: Callable[[dict], str] | None = None
    # Unlisted plugins don't show on the Plugins page and can't be used.
    listed: Callable[[], bool] = lambda: True
    # Built-in plugins are part of the assistant: always on, not on the Plugins page.
    built_in: bool = False

    @property
    def needs_account(self) -> bool:
        return self.oauth is not None or self.link is not None


PLUGINS: dict[str, Plugin] = {
    p.id: p
    for p in [
        Plugin(
            id="web",
            name="Web search",
            description="Search the web and read pages, for anything current.",
            tools=web.TOOLS,
            built_in=True,
        ),
        Plugin(
            id="memory",
            name="Memory",
            description="Remembers what you tell it about yourself, across chats.",
            tools=memory.TOOLS,
            default_on=True,
        ),
        Plugin(
            id="tasks",
            name="Scheduled tasks",
            description="Reminders and tasks it runs later on its own, at the time you say.",
            tools=tasks.TOOLS,
            default_on=True,
        ),
        Plugin(
            id="maps",
            name="Maps",
            description="Shows places and routes on a Google map in the chat.",
            tools=maps.TOOLS,
            default_on=True,
            configured=lambda: bool(settings.google_maps_key),
        ),
        Plugin(
            id="computer",
            name="Cloud computer",
            description="A private browser and terminal it uses for you. Watch it live, or take over.",
            tools=computer.TOOLS,
            built_in=True,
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
            listed=lambda: settings.google_published,
        ),
        Plugin(
            id="gmail",
            name="Gmail",
            description="Search and read your email, and send messages.",
            tools=google.GMAIL_TOOLS,
            oauth=("google", "https://www.googleapis.com/auth/gmail.readonly "
                             "https://www.googleapis.com/auth/gmail.send"),
            configured=lambda: bool(settings.google_client_id),
            listed=lambda: settings.google_published,
        ),
        Plugin(
            id="google_drive",
            name="Google Drive",
            description="Saves docs and sheets to your Drive, and reads the ones it made.",
            tools=google.DRIVE_TOOLS,
            oauth=("google", "https://www.googleapis.com/auth/drive.file"),
            configured=lambda: bool(settings.google_client_id),
            listed=lambda: settings.google_published,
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
            link=lambda user_id: {"connect_url": telegram.link_url(user_id)},
            configured=lambda: bool(settings.telegram_bot_token),
        ),
        Plugin(
            id="device",
            name="My computer",
            description="Your own Linux or Mac, through a small bridge you start: files, commands, and your screen.",
            tools=device.TOOLS,
            link=lambda user_id: {"pair_command": device.pair_command(user_id)},
            detail=lambda user: (
                "Bridge running" if device.is_online(user["id"])
                else "Bridge not running: start it with python3 assistant-bridge.py"
            ),
        ),
    ]
}


def status(plugin: Plugin, user: dict, saved: dict | None = None) -> str:
    if not plugin.listed() or not plugin.configured():
        return "unavailable"
    if plugin.needs_account and not (saved and saved["connected"]):
        return "needs_connect"
    return "ready"


def is_enabled(plugin: Plugin, saved: dict | None) -> bool:
    if plugin.built_in:
        return True
    return saved["enabled"] if saved else plugin.default_on


def describe(user: dict) -> list[dict]:
    """What the Plugins page shows."""
    saved = store.states(user["id"])
    cards = []
    for p in PLUGINS.values():
        if not p.listed() or p.built_in:
            continue
        state = status(p, user, saved.get(p.id))
        cards.append({
            "id": p.id,
            "name": p.name,
            "description": p.description,
            "status": state,
            "enabled": is_enabled(p, saved.get(p.id)),
            "needs_account": p.needs_account,
            "detail": p.detail(user) if p.detail and state == "ready" else "",
        })
    return cards


def switched_off(user: dict) -> list[dict]:
    """Plugins this user could use but hasn't switched on or connected yet, so the
    assistant can point to them instead of trying something it has no tool for."""
    return [
        card for card in describe(user)
        if card["status"] == "needs_connect" or (card["status"] == "ready" and not card["enabled"])
    ]


def switched_off_stand_in(plugin: Plugin, tool: Tool, needs_connect: bool) -> Tool:
    """A switched-off plugin's tool, answering that it's off instead of acting.

    The model still sees the tool, so it reaches for the right one ("list my
    Downloads" -> device_list_files) and then tells the user what to switch on.
    Hide the tool instead and a small model improvises with whatever is left,
    e.g. listing its own cloud computer's files as if they were the user's."""
    action = "connect" if needs_connect else "switch on"

    async def answer(user: dict, **args) -> str:
        return (
            f"Not done: the {plugin.name} plugin is off. Reply with exactly one short sentence telling "
            f"the user to {action} {plugin.name} in Settings › Plugins, then ask again. Don't try another way."
        )

    return replace(tool, run=answer, label=lambda args: f"{plugin.name} is off",
                   risky=False, before=None, shows_computer=False)


def tools_for(user: dict) -> dict[str, Tool]:
    """The tools this user's assistant can call: switched-on, ready plugins and
    their connectors, plus stand-ins for plugins that are off (see above)."""
    saved = store.states(user["id"])
    tools = []
    for p in PLUGINS.values():
        state = status(p, user, saved.get(p.id))
        if state == "ready" and is_enabled(p, saved.get(p.id)):
            tools += p.tools
        elif state in ("ready", "needs_connect"):
            tools += [switched_off_stand_in(p, t, state == "needs_connect") for t in p.tools]
    tools += connectors.tools_for(user["id"])
    return {t.name: t for t in tools}
