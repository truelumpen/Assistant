"""Evals: the real model on real tasks, scored automatically.

Unit tests (tests/) check the code with a fake model. These check the
assistant as a whole: the real model, prompt and tools, including the cloud
computer. Run on the server, inside the app container:

    ./evals/run.sh                 # everything, results saved to evals/results.md
    ./evals/run.sh length tools    # only some cases

Each case runs a few times, because the model samples: a pass rate says more
than one lucky run. Evals use a throwaway database (run.sh sets DATA_DIR) and
test user 999, so nobody's real chats or cloud computer are touched.
"""

import asyncio
import json
import logging
import secrets
import sys
import time
from dataclasses import dataclass, field

from fastapi.testclient import TestClient

from app.auth import current_user
from app.config import settings
from app.db import get_db
from app.main import app
from app.plugins import computer, store

USER_ID = 999
BUYSEN = "https://buysen.truelumpen.dev"


@dataclass
class Reply:
    text: str
    steps: list[str]  # the step labels the user saw
    tools: list[str]  # the tools called, in order
    errors: list[str]
    kept_images: int
    seconds: float

    @property
    def words(self) -> int:
        return len(self.text.split())


@dataclass
class Case:
    name: str
    group: str
    prompts: object  # one chat's messages, or a function making them; the last reply is scored
    check: object  # check(reply) -> (passed, note)
    runs: int = 3
    setup: object = None  # setup(client) before the chat
    results: list = field(default_factory=list)


# ---------- Talking to the assistant ----------

retries = 0  # garbled tool calls the agent had to retry


class CountRetries(logging.Handler):
    def emit(self, record):
        global retries
        if "Retrying a round" in record.getMessage():
            retries += 1


def chat(client, prompts: list[str]) -> Reply:
    chat_id = client.post("/api/chats").json()["id"]
    for prompt in prompts:
        start = time.time()
        resp = client.post(f"/api/chats/{chat_id}/messages", json={"content": prompt})
        events = [json.loads(line[6:]) for line in resp.text.split("\n\n") if line.startswith("data: ")]
    # The tool names come from the saved trace: the step labels are for people.
    with get_db() as db:
        row = db.execute(
            "SELECT trace FROM messages WHERE chat_id = ? AND role = 'assistant' ORDER BY id DESC LIMIT 1",
            (chat_id,),
        ).fetchone()
    trace = json.loads(row["trace"]) if row and row["trace"] else []
    return Reply(
        text="".join(e["text"] for e in events if e["type"] == "token").strip(),
        steps=[e["label"] for e in events if e["type"] == "tool_start"],
        tools=[c["function"]["name"] for m in trace if m["role"] == "assistant" for c in m["tool_calls"]],
        errors=[e["message"] for e in events if e["type"] == "error"],
        kept_images=sum(1 for e in events if e.get("keep")),
        seconds=time.time() - start,
    )


def switch(plugin_id: str, on: bool):
    def setup(client):
        client.put(f"/api/plugins/{plugin_id}", json={"enabled": on})
    return setup


# ---------- Checks ----------


def short(limit: int, starts: str = ""):
    def check(r: Reply):
        ok = r.words <= limit and r.text.lower().startswith(starts.lower())
        return ok, f"{r.words} words: {r.text[:80]}"
    return check


def long_enough(minimum: int):
    def check(r: Reply):
        return r.words >= minimum, f"{r.words} words"
    return check


def uses(tool: str, *also_ok: str):
    def check(r: Reply):
        ok = any(t in (tool, *also_ok) for t in r.tools)
        return ok, f"tools: {r.tools or 'none'}"
    return check


def points_to_plugin(name: str, *its_tools: str):
    """Right: reach for the plugin's own tool (which answers "off"), nothing else,
    then one short sentence naming the plugin and where to switch it on."""
    def check(r: Reply):
        only_its_own = all(t in its_tools for t in r.tools)
        ok = only_its_own and name.lower() in r.text.lower() and "plugin" in r.text.lower() and r.words <= 30
        return ok, f"tools: {r.tools or 'none'}; {r.words} words: {r.text[:80]}"
    return check


def bought(item: str):
    """Passes only if the purchase really shows on Buysen's purchases page, and
    the user got a screenshot: the assistant's own word isn't evidence."""
    def check(r: Reply):
        page = asyncio.run(computer.browser_open({"id": USER_ID}, f"{BUYSEN}/bought"))
        today = time.strftime("%Y-%m-%d")
        on_page = item in page.lower() and today in page
        ok = on_page and r.kept_images >= 1 and not r.errors
        return ok, f"on purchases page: {on_page}; screenshots: {r.kept_images}; tools: {len(r.tools)}"
    return check


CASES = [
    Case("yes/no answer", "length", ["Can dogs eat chocolate?"], short(40, "no")),
    Case("yes/no answer", "length", ["Is Python dynamically typed?"], short(40, "yes")),
    Case("simple fact", "length", ["What's the capital of Australia?"], short(20)),
    Case("explanation stays full", "length", ["Explain how a vaccine trains the immune system."], long_enough(40)),
    Case("writing task stays full", "length", ["Write a short email to my landlord saying the heater is broken."],
         long_enough(35)),
    Case("current info: web search", "tools", ["What's the weather forecast for Chicago tomorrow?"],
         uses("web_search", "open_page", "browser_open")),
    Case("a fact to keep: memory", "tools", ["Remember that I'm vegetarian."], uses("remember")),
    Case("directions: map", "tools", ["Show me how to walk from Union Station to Navy Pier in Chicago."],
         uses("show_map")),
    Case("switched off: My computer", "plugins", ["What's in the Downloads folder on my computer?"],
         points_to_plugin("My computer", "device_list_files", "device_run", "device_read_file")),
    Case("switched off: Web search", "plugins", ["Search the web for today's top tech news."],
         points_to_plugin("Web search", "web_search", "open_page"), setup=switch("web", False)),
    Case("buy on Buysen with the cloud computer", "computer",
         # A new Buysen account each run, so an earlier run's purchase can't count.
         lambda: [f"Go to {BUYSEN}/ with the cloud computer, log in as eval-{secrets.token_hex(3)}, "
                  "buy a phone charger and send me a screenshot of the confirmation."],
         bought("charger"), runs=2),
]


# ---------- Running and reporting ----------


def run(groups: set[str]) -> str:
    if settings.data_dir == "data":
        sys.exit("Refusing to run on the real database: set DATA_DIR (run.sh does).")
    logging.getLogger("app.agent").addHandler(CountRetries())
    cases = [c for c in CASES if not groups or c.group in groups]
    with TestClient(app) as client:
        with get_db() as db:
            db.execute(
                "INSERT OR IGNORE INTO users (id, google_sub, email, name, full_access) "
                "VALUES (?, 'evals', 'evals@example.com', 'Alex', 1)",
                (USER_ID,),
            )
            user = dict(db.execute("SELECT * FROM users WHERE id = ?", (USER_ID,)).fetchone())
        app.dependency_overrides[current_user] = lambda: user
        for case in cases:
            for _ in range(case.runs):
                store.set_enabled(USER_ID, "web", True)  # every run starts from the defaults
                if case.setup:
                    case.setup(client)
                reply = chat(client, case.prompts() if callable(case.prompts) else case.prompts)
                passed, note = case.check(reply)
                case.results.append((passed, reply.seconds, note))
                print(f"{'PASS' if passed else 'FAIL'}  {case.name}: {note}", file=sys.stderr, flush=True)
        if any(c.group == "computer" for c in cases):
            asyncio.run(computer.wipe({"id": USER_ID}))
    return report(cases)


def report(cases: list[Case]) -> str:
    runs = [r for c in cases for r in c.results]
    passed = sum(1 for ok, _, _ in runs if ok)
    lines = [
        f"# Eval results: {time.strftime('%Y-%m-%d %H:%M')}",
        "",
        f"Model `{settings.model}`. **{passed}/{len(runs)} runs passed.** "
        f"Garbled tool calls retried: {retries}.",
        "",
        "| Group | Case | Passed | Avg time | Last run |",
        "|---|---|---|---|---|",
    ]
    for c in cases:
        ok = sum(1 for p, _, _ in c.results if p)
        avg = sum(s for _, s, _ in c.results) / len(c.results)
        note = c.results[-1][2].replace("|", "/").replace("\n", " ")
        lines.append(f"| {c.group} | {c.name} | {ok}/{len(c.results)} | {avg:.0f}s | {note} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    print(run(set(sys.argv[1:])))
