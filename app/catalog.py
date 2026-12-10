"""The tool catalog: which tools the model gets for each turn.

All 35 tools cost qwen ~3,600 tokens a round, and a small model picks worse from
a long list. So a turn starts with the always-on tools (web, memory, connectors)
plus the plugins its words call for: "Remind me to drive to the grocery store on
Saturday" loads Scheduled tasks ("remind", "on Sat") and Maps ("drive"). Plugins
the last replies used stay loaded, so "go on" keeps the browser. Anything else
is listed in use_tools, which loads a plugin mid-turn.
"""

import re

from app.plugins.registry import PLUGINS, groups_for
from app.tools.base import Tool

RECENT_REPLIES = 2  # plugins used in this many earlier replies stay loaded
# A browsing request that also wants the cloud computer's terminal says so.
SHELL_WORDS = re.compile(r"\bterminal|\bcommand|\bshell\b|\bscript|\binstall|\brun\b|\bbash\b|\bpython\b", re.IGNORECASE)
GUIDES = "<<tool guides>>"  # where in the system prompt the loaded plugins' guides go


class Toolbox:
    def __init__(self, user: dict, messages: list[dict], browsing: bool = False):
        self.user = user
        self.groups = groups_for(user)
        self.browsing = browsing
        group_of = {t.name: g for g, tools in self.groups.items() for t in tools}
        request = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        self.wants_shell = bool(SHELL_WORDS.search(request))
        self.loaded = {
            g for g in self.groups
            if g not in PLUGINS or not PLUGINS[g].cues
            or re.search(PLUGINS[g].cues, request, re.IGNORECASE)
        }
        self.loaded |= {group_of[n] for n in recently_used(messages) if n in group_of}
        if browsing and "computer" in self.groups:
            self.loaded.add("computer")

    def tools(self) -> dict[str, Tool]:
        tools = {t.name: t for g in self.groups if g in self.loaded for t in self.groups[g]}
        if self.browsing and "browser_open" in tools:
            # Told not to, qwen still read pages with these instead of the browser.
            tools.pop("web_search", None)
            tools.pop("open_page", None)
            if not self.wants_shell:
                # Measured: asked to open a site on the cloud computer, qwen ran
                # `xdg-open` in its terminal in 2 of 12 tries, found no browser there,
                # and still said the page was open.
                tools.pop("run_command", None)
        if self.unloaded():
            tools["use_tools"] = self.catalog_tool()
        return tools

    def find(self, name: str) -> Tool | None:
        """A tool by name, loading its plugin if it wasn't: the model may know a
        tool from earlier in the chat, and there's no reason to refuse it."""
        for g, tools in self.groups.items():
            for t in tools:
                if t.name == name:
                    self.loaded.add(g)
                    return t
        return None

    def fresh(self, name: str) -> Tool | None:
        """find(), after reading again what the user has switched on and connected:
        what's allowed is decided when a tool runs, not when the turn began. A plugin
        switched off meanwhile answers as its "this is off" stand-in; a removed
        connector is no tool at all."""
        self.groups = groups_for(self.user)
        return self.find(name)

    def unloaded(self) -> list[str]:
        return [g for g in self.groups if g not in self.loaded]

    def guides(self) -> str:
        lines = []
        for g in self.groups:
            if g in self.loaded and g in PLUGINS:
                lines += [line for line in PLUGINS[g].guide.splitlines() if line and line not in lines]
        return "\n".join(lines)

    def load(self, group: str) -> str:
        if group not in self.groups:
            return f"Error: there is no toolbox called {group}."
        self.loaded.add(group)
        names = ", ".join(t.name for t in self.groups[group])
        guide = PLUGINS[group].guide if group in PLUGINS else ""
        return f"Loaded: {names}. Use them now.{chr(10) + guide if guide else ''}"

    def catalog_tool(self) -> Tool:
        rest = self.unloaded()
        listing = "\n".join(f"- {g}: {PLUGINS[g].use_when}" for g in rest)

        async def run(user: dict, toolbox: str = "") -> str:
            return self.load(toolbox)

        return Tool(
            name="use_tools",
            description=f"Load more tools when the task needs them. Not loaded yet:\n{listing}",
            parameters={
                "type": "object",
                "properties": {"toolbox": {"type": "string", "enum": rest}},
                "required": ["toolbox"],
            },
            run=run,
            label=lambda args: "Getting more tools",
        )


def recently_used(messages: list[dict]) -> set[str]:
    """Tools called in the last RECENT_REPLIES replies before this request."""
    names, replies = set(), 0
    for m in reversed(messages[:-1]):
        if m["role"] == "user" and not m.get("pinned"):
            replies += 1
            if replies > RECENT_REPLIES:
                break
        for call in m.get("tool_calls") or []:
            names.add(call["function"].get("name"))
    return names


def add_guides(messages: list[dict], toolbox: Toolbox) -> None:
    """Puts the loaded plugins' how-to lines into the system prompt."""
    if messages and messages[0]["role"] == "system" and GUIDES in messages[0]["content"]:
        guides = toolbox.guides()
        if rest := toolbox.unloaded():
            # Listed here too: in the tool's description alone, qwen web-searched "Show me
            # Navy Pier" instead of loading Maps (0/3).
            guides += "\n- More tools load with use_tools when a task needs them: " + "; ".join(
                f"{g} ({PLUGINS[g].use_when})" for g in rest if g in PLUGINS) + "."
        guides = guides.strip("\n")
        messages[0]["content"] = messages[0]["content"].replace(GUIDES + "\n", guides + "\n" if guides else "")
