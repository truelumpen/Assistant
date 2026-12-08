"""Every plugin, and which tools a given user's assistant may use right now.

A plugin's status for a user is one of:
- "unavailable": this server has no keys for it (e.g. no GitHub app set up)
- "needs_connect": it needs an account and the user hasn't connected one
- "ready": usable; its tools reach the model whenever the user has it switched on
"""

from collections.abc import Callable
from dataclasses import dataclass, replace

from app.config import settings
from app.plugins import computer, connectors, device, github, maps, notion, store, telegram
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
    # Built-in plugins are part of the assistant: always on, not on the Plugins page.
    built_in: bool = False
    # The tool catalog (app/catalog.py): words in a request that call for this
    # plugin's tools, when to use them (for the model's catalog), and how (added
    # to the system prompt while its tools are loaded). No cues: always loaded.
    cues: str = ""
    use_when: str = ""
    guide: str = ""

    @property
    def needs_account(self) -> bool:
        return self.oauth is not None or self.link is not None


# ---------- The catalog's cues and guides ----------
# Cues are deliberately broad: loading a plugin it didn't need costs a few hundred
# tokens; missing one leaves the model to find it in the catalog (use_tools).
DAYS = r"mon|tue|wed|thu|fri|sat|sun"
TASK_CUES = (
    rf"\bremind|\bschedul|\balarm|\bevery (day|morning|evening|night|week|hour|weekday|{DAYS})|"
    rf"\b(tomorrow|tonight|later today|daily|weekly|weekdays?|each (day|week)|times a (day|week))\b|"
    rf"\bin \d+ ?(min|hour|h\b|day)|\bat \d{{1,2}}(:\d\d)?\s*(am|pm)?\b|\bon ({DAYS})|"
    r"\b(my|the) (tasks|reminders|schedule)\b"
)
MAP_CUES = (
    r"\bmaps?\b|\broute|\bdirections?\b|\bdriv(e|ing)\b|\bwalk(ing)? to\b|\bcommute|\bhow far\b|"
    r"\bdistance|\bnear(by| me| here)\b|\bwhere\b|\bshow me\b|\baddress|\bget (to|there|home)\b|\btrip to\b|\bnavigat"
)
COMPUTER_CUES = (
    r"\bbrowser|\bcloud computer|\bwebsite|\bweb ?site|https?://|\b[\w-]+\.(com|org|net|io|ai|dev|app|co)\b|"
    r"\blog ?in|\bsign ?(in|up)|\bclick|\bfill (in|out)|\bform\b|\b(buy|order|book|purchase|checkout|cart)\b|"
    r"\bterminal|\bcommand|\binstall"
)
DEVICE_CUES = (
    r"\bmy (own )?(computer|laptop|mac|pc|machine|screen|desktop|files?|folders?|downloads|documents|terminal)\b|"
    r"\bon my (computer|laptop|mac|pc|machine)\b"
)
TASK_GUIDE = (
    "- To remind the user or do something later, use schedule_task."
)
CLOUD_VS_OWN = (
    "- Your cloud computer (browser_ tools, run_command) is your own machine in the cloud. The user's "
    "own computer and files are only reachable with the device_ tools."
)
COMPUTER_GUIDE = (
    "- To do anything on a website (log in, search a shop, buy, fill in a form), use the browser_ "
    "tools of your cloud computer. web_search and open_page only read pages; they can't click or log in.\n"
    "- Don't ask for passwords in the chat. If a site needs a login the user hasn't given you, or "
    "shows a CAPTCHA, tell them to press Take over in the computer view, do it, then press Hand back "
    "and tell you to continue.\n" + CLOUD_VS_OWN
)
DEVICE_GUIDE = CLOUD_VS_OWN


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
            cues=TASK_CUES,
            use_when="reminders and anything to do later or on a schedule",
            guide=TASK_GUIDE,
        ),
        Plugin(
            id="maps",
            name="Maps",
            description="Shows places and routes on a Google map in the chat.",
            tools=maps.TOOLS,
            default_on=True,
            configured=lambda: bool(settings.google_maps_key),
            cues=MAP_CUES,
            use_when="places, addresses, routes, directions, trips",
        ),
        Plugin(
            id="computer",
            name="Cloud computer",
            description="A private browser and terminal it uses for you. Watch it live, or take over.",
            tools=computer.TOOLS,
            built_in=True,
            configured=lambda: bool(settings.computer_manager_url),
            cues=COMPUTER_CUES,
            use_when="doing things on websites: log in, click, fill forms, buy, book; running commands",
            guide=COMPUTER_GUIDE,
        ),
        Plugin(
            id="github",
            name="GitHub",
            description="Your repositories, issues and files, and opening new issues.",
            tools=github.TOOLS,
            oauth=("github", "repo"),
            configured=lambda: bool(settings.github_client_id),
            cues=r"\bgit ?hub\b|\brepo(s|sitor(y|ies))?\b|\bissues?\b|pull request",
            use_when="the user's GitHub repositories, issues and files",
        ),
        Plugin(
            id="notion",
            name="Notion",
            description="Search, read and create pages you share with Assistant.",
            tools=notion.TOOLS,
            oauth=("notion", ""),
            configured=lambda: bool(settings.notion_client_id),
            cues=r"\bnotion\b|\bnotes?\b",
            use_when="the user's Notion pages and notes",
        ),
        Plugin(
            id="telegram",
            name="Telegram",
            description="Lets Assistant message you on Telegram when you ask it to.",
            tools=telegram.TOOLS,
            link=lambda user_id: {"connect_url": telegram.link_url(user_id)},
            configured=lambda: bool(settings.telegram_bot_token),
            cues=r"\btelegram\b|\b(message|text|ping|notify) me\b|\bsend (it|this|that|them) to me\b",
            use_when="messaging the user on Telegram",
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
            cues=DEVICE_CUES,
            use_when="the user's own computer: their files, folders, apps and screen",
            guide=DEVICE_GUIDE,
        ),
    ]
}


def status(plugin: Plugin, user: dict, saved: dict | None = None) -> str:
    if not plugin.configured():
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
        if p.built_in:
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


def groups_for(user: dict) -> dict[str, list[Tool]]:
    """The tools this user's assistant can call, by plugin: switched-on, ready plugins
    and their connectors (as "connectors"), plus stand-ins for plugins that are off
    (see above)."""
    saved = store.states(user["id"])
    groups = {}
    for p in PLUGINS.values():
        state = status(p, user, saved.get(p.id))
        if state == "ready" and is_enabled(p, saved.get(p.id)):
            groups[p.id] = list(p.tools)
        elif state in ("ready", "needs_connect"):
            groups[p.id] = [switched_off_stand_in(p, t, state == "needs_connect") for t in p.tools]
    # A connector called "Web" with a tool "search" would be named web_search and
    # take the built-in tool's place: its own tools never replace the assistant's.
    own = {t.name for p in PLUGINS.values() for t in p.tools}
    if mcp := [t for t in connectors.tools_for(user["id"]) if t.name not in own]:
        groups["connectors"] = mcp
    return groups


def tools_for(user: dict) -> dict[str, Tool]:
    """All of them, by name."""
    return {t.name: t for tools in groups_for(user).values() for t in tools}
