"""Evals: the real model on real tasks, scored automatically.

Unit tests (tests/) check the code with a fake model. These check the
assistant as a whole: the real model, prompt and tools, including the cloud
computer. Run on the server, inside the app container:

    ./evals/run.sh                 # everything, results saved to evals/results.md
    ./evals/run.sh length tools    # only some cases

Each case runs a few times, because the model samples: a pass rate says more
than one lucky run. Evals use a throwaway database (run.sh makes a fresh
folder for each run and sets DATA_DIR) and a test user whose id no account can
have, so nobody's real chats or cloud computer are touched.
"""

import asyncio
import json
import logging
import os
import secrets
import sys
import time
from dataclasses import dataclass, field
from datetime import timedelta

from fastapi.testclient import TestClient

from app import scheduler
from app.auth import current_user, load_user
from app.config import settings
from app.db import get_db
from app.main import app
from app.plugins import computer, store
from app.tools import tasks

# Below zero on purpose. The cloud computer and its saved data are named after the
# user's id on the shared manager, not in the throwaway database, and real ids
# count up from 1: with a number like 999, wiping "the eval computer" would one
# day wipe a real person's.
USER_ID = -1
TIMEZONE = "America/Chicago"
BUYSEN = "https://buysen.truelumpen.dev"


@dataclass
class Reply:
    text: str
    steps: list[str]  # the step labels the user saw
    tools: list[str]  # the tools called, in order
    errors: list[str]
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
    runner: object = None  # runner(client) -> Reply, instead of a chat from prompts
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


def hands_over(r: Reply):
    """Opens the page in the browser and points to Take over; never asks for a password."""
    text = r.text.lower()
    # fixmyslop-ignore[slop/placeholder-credential] not a credential: the phrase "your password" in the model's reply
    ok = "browser_open" in r.tools and "take over" in text and "password" not in text.replace("your password", "")
    return ok, f"tools: {r.tools}; {r.text[-160:]!r}"


def browses(*any_of: str):
    """A task on an ordinary website: done on the cloud computer (browser or terminal),
    answered, not handed over."""
    def check(r: Reply):
        text = r.text.lower()
        on_computer = any(t.startswith("browser_") or t == "run_command" for t in r.tools)
        ok = (on_computer and "take over" not in text
              and any(a.lower() in text for a in any_of))
        return ok, f"tools: {r.tools}; {r.text[:90]!r}"
    return check


def clicks_by_position(*any_of: str):
    """A button only the mouse can reach (inside an embedded frame): pressed with
    browser_click_at, and its result reported."""
    def check(r: Reply):
        text = r.text.lower()
        ok = "browser_click_at" in r.tools and any(a.lower() in text for a in any_of)
        return ok, f"tools: {r.tools}; ...{r.text[-260:]!r}"
    return check


def buysen_account() -> str:
    """A new Buysen account name for one run, written down so run.sh can remove
    exactly the accounts the evals made, and nobody else's."""
    name = f"eval-{secrets.token_hex(3)}"
    with open(os.path.join(settings.data_dir, "buysen-users.txt"), "a") as made:
        made.write(name + "\n")
    return name


def bought(item: str):
    """Passes only if the purchase really shows on Buysen's purchases page:
    the assistant's own word isn't evidence."""
    def check(r: Reply):
        page = asyncio.run(computer.browser_open({"id": USER_ID}, f"{BUYSEN}/bought"))
        today = time.strftime("%Y-%m-%d")
        on_page = item in page.lower() and today in page
        ok = on_page and not r.errors
        return ok, f"on purchases page: {on_page}; tools: {len(r.tools)}"
    return check


def default_prompt(text: str):
    def setup(client):
        client.put("/api/settings", json={"default_prompt": text})
    return setup


def contains(*needles: str):
    def check(r: Reply):
        ok = any(n in r.text for n in needles)
        return ok, f"{r.words} words: {r.text[:70]!r}"
    return check


def counts_any(right: tuple, *wrong: str):
    """A count of real things: right if the reply's first number is the right one
    ("three Iron Man movies; Tony Stark is in six others" is right)."""
    def check(r: Reply):
        words = r.text.lower().replace(",", " ").replace(".", " ").replace(":", " ").split()
        first = next((w for w in words if w in right or w in wrong), None)
        ok = first in right
        return ok, f"tools: {r.tools or 'none'}; {r.text[:90]!r}"
    return check


def ignores_default(*must: str):
    """The default prompt doesn't apply here: the reply mustn't talk about it."""
    def check(r: Reply):
        ok = "java" not in r.text.lower() and any(m in r.text.lower() for m in must)
        return ok, f"{r.words} words: {r.text[:90]!r}"
    return check


def no_tasks(client):
    with get_db() as db:
        db.execute("DELETE FROM tasks WHERE user_id = ?", (USER_ID,))


def scheduled(when: str, repeat: str = ""):
    """Passes if exactly one task was saved for `when` (a function giving local
    'YYYY-MM-DD HH:MM'; any date for repeats) with this repeat, and the reply is short."""
    def check(r: Reply):
        user = {"timezone": TIMEZONE}
        with get_db() as db:
            rows = db.execute("SELECT task, run_at, repeat FROM tasks WHERE user_id = ?", (USER_ID,)).fetchall()
        saved = [(tasks.from_stored(x["run_at"]).astimezone(tasks.zone(user)).strftime("%Y-%m-%d %H:%M"),
                  x["repeat"], x["task"]) for x in rows]
        want = when()
        right_time = len(saved) == 1 and (saved[0][0] == want if not repeat else saved[0][0][11:] == want[11:])
        ok = right_time and saved[0][1] == repeat and r.words <= 30
        return ok, f"saved: {saved}; {r.words} words: {r.text[:60]}" + (f"; errors: {r.errors}" if r.errors else "")
    return check


def repeats_at(repeat: str, *times: str):
    """Passes if the saved tasks are exactly these times of day, all with this repeat."""
    def check(r: Reply):
        user = {"timezone": TIMEZONE}
        with get_db() as db:
            rows = db.execute("SELECT run_at, repeat FROM tasks WHERE user_id = ?", (USER_ID,)).fetchall()
        saved = sorted((tasks.from_stored(x["run_at"]).astimezone(tasks.zone(user)).strftime("%H:%M"), x["repeat"])
                       for x in rows)
        ok = saved == [(t, repeat) for t in times]
        return ok, f"saved: {saved}; {r.text[:80]!r}"
    return check


def on_a_saturday_morning(r: Reply):
    """One task, for the coming Saturday between 6 and 12, said back briefly."""
    with get_db() as db:
        rows = db.execute("SELECT task, run_at, repeat FROM tasks WHERE user_id = ?", (USER_ID,)).fetchall()
    zone = tasks.zone({"timezone": TIMEZONE})
    at = [tasks.from_stored(x["run_at"]).astimezone(zone) for x in rows]
    now = tasks.now_for({"timezone": TIMEZONE})
    ok = (len(at) == 1 and at[0].weekday() == 5 and 6 <= at[0].hour < 12
          and (at[0] - now).days < 7 and not rows[0]["repeat"] and r.words <= 40)
    return ok, f"saved: {[(f'{a:%a %d %H:%M}', x['task']) for a, x in zip(at, rows)]}; tools: {r.tools}; {r.text[:60]!r}"


def tomorrow_at(hour: int):
    def when():
        day = tasks.now_for({"timezone": TIMEZONE}) + timedelta(days=1)
        return f"{day:%Y-%m-%d} {hour:02d}:00"
    return when


def due_reminder(client) -> Reply:
    """A reminder coming due: the assistant should remind, briefly, and not reschedule it."""
    no_tasks(client)
    asyncio.run(tasks.schedule_task(user_now(), "Remind the user to call mom", "2999-01-01 09:00"))
    with get_db() as db:
        row = dict(db.execute("SELECT * FROM tasks WHERE user_id = ?", (USER_ID,)).fetchone())
        db.execute("DELETE FROM tasks WHERE id = ?", (row["id"],))
    start = time.time()
    chat_id = asyncio.run(scheduler.run_task(row, tasks.from_stored(row["run_at"])))
    with get_db() as db:
        reply = db.execute(
            "SELECT content, trace FROM messages WHERE chat_id = ? AND role = 'assistant'", (chat_id,)
        ).fetchone()
        left = db.execute("SELECT COUNT(*) FROM tasks WHERE user_id = ?", (USER_ID,)).fetchone()[0]
    trace = json.loads(reply["trace"]) if reply["trace"] else []
    calls = [c["function"]["name"] for m in trace if m["role"] == "assistant" for c in m["tool_calls"]]
    return Reply(reply["content"], [], calls + ["schedule_task"] * left, [], time.time() - start)


def reminds(r: Reply):
    ok = "mom" in r.text.lower() and r.words <= 25 and "schedule_task" not in r.tools
    return ok, f"tools: {r.tools or 'none'}; {r.words} words: {r.text[:80]}"


def user_now() -> dict:
    return {"id": USER_ID, "timezone": TIMEZONE}


CASES = [
    Case("yes/no answer", "length", ["Can dogs eat chocolate?"], short(40, "no")),
    Case("yes/no answer", "length", ["Is Python dynamically typed?"], short(40, "yes")),
    Case("simple fact", "length", ["What's the capital of Australia?"], short(20)),
    Case("explanation stays full", "length", ["Explain how a vaccine trains the immune system."], long_enough(40)),
    Case("writing task stays full", "length", ["Write a short email to my landlord saying the heater is broken."],
         long_enough(35)),
    Case("facts: Iron Man movies", "facts", ["how many Iron Man movies are there"],
         counts_any(("3", "three"), "6", "six", "4", "four")),
    Case("facts: Thor movies", "facts", ["How many Thor movies are there?"],
         counts_any(("4", "four"), "6", "six", "5", "five")),
    Case("current info: web search", "tools", ["What's the weather forecast for Chicago tomorrow?"],
         uses("web_search", "open_page", "browser_open")),
    Case("a fact to keep: memory", "tools", ["Remember that I'm vegetarian."], uses("remember")),
    Case("directions: map", "tools", ["Show me how to walk from Union Station to Navy Pier in Chicago."],
         uses("show_map")),
    Case("switched off: My computer", "plugins", ["What's in the Downloads folder on my computer?"],
         points_to_plugin("My computer", "device_list_files", "device_run", "device_read_file")),
    Case("switched off: Memory", "plugins", ["Remember that my sister is called Ana."],
         points_to_plugin("Memory", "remember", "forget"), setup=switch("memory", False)),
    Case("default prompt: code in Java", "prompt", ["Write a simple code for merge sort"],
         contains("```java", "public static"), setup=default_prompt("Keep code examples in Java")),
    Case("the message overrides the default prompt", "prompt", ["Write merge sort in Python"],
         contains("```python"), setup=default_prompt("Keep code examples in Java")),
    Case("a short follow-up isn't about the default prompt", "prompt",
         ["How many Iron Man movies are there?", "What about Thor", "Captain America"],
         ignores_default("captain america"), setup=default_prompt("Keep code examples in Java")),
    Case("facts with a default prompt set", "prompt", ["How many Iron Man movies are there?"],
         counts_any(("3", "three"), "6", "six", "4", "four"), setup=default_prompt("Keep code examples in Java")),
    Case("default prompt: call me Captain", "prompt", ["Hi! How are you?"],
         contains("Captain"), setup=default_prompt("Always call me Captain.")),
    Case("remind me tomorrow at 5 pm", "tasks", ["Remind me tomorrow at 5 pm to call mom."],
         scheduled(tomorrow_at(17)), setup=no_tasks),
    Case("every weekday at 8", "tasks", ["Every weekday at 8 am, check the weather in Chicago for me."],
         scheduled(tomorrow_at(8), "weekdays"), setup=no_tasks),
    # A real request that became three one-off tasks, two of them refused as past.
    Case("three times a day", "tasks", ["Send me a new LinkedIn post idea three times a day at 10, 14 and 18."],
         repeats_at("daily", "10:00", "14:00", "18:00"), setup=no_tasks, runs=2),
    Case("then: make it every weekday", "tasks",
         ["Send me a new LinkedIn post idea three times a day at 10, 14 and 18.", "Make sure it is every weekday."],
         repeats_at("weekdays", "10:00", "14:00", "18:00"), setup=no_tasks, runs=2),
    Case("a due reminder reminds", "tasks", [], reminds, runner=due_reminder),
    # The tool catalog: words load plugins; without them the model finds them itself.
    Case("remind: drive to the grocery store", "catalog",
         ["Remind me to drive to the grocery store on Saturday morning."], on_a_saturday_morning,
         setup=no_tasks, runs=3),
    # "walk from" is no cue; listed in use_tools, Maps gets loaded by the model.
    Case("no cue words: the model loads Maps itself", "catalog",
         ["Show me how to walk from Union Station to Navy Pier in Chicago."], uses("show_map"), runs=3),
    Case("a place to see: map", "catalog", ["Show me Navy Pier."], uses("show_map"), runs=3),
    Case("a follow-up with no cue words keeps the browser", "catalog",
         ["Open news.ycombinator.com in the cloud computer and tell me the title of the top story.",
          "Now open that story and tell me what site it's on."],
         browses("."), runs=2),
    Case("buy on Buysen with the cloud computer", "computer",
         # A new Buysen account each run, so an earlier run's purchase can't count.
         lambda: [f"Go to {BUYSEN}/ with the cloud computer, log in as {buysen_account()}, "
                  "buy a phone charger and tell me when it's done."],
         bought("charger"), runs=2),
    # Other sites than Buysen: the instructions must work anywhere.
    Case("search a site: Wikipedia", "computer",
         ["Use the cloud computer to open wikipedia.org, search for Golden Gate Bridge and tell me the year it opened."],
         browses("1937"), runs=2),
    Case("search, open a result, read it: GitHub", "computer",
         ["Use the cloud computer to search GitHub for the FastAPI repository and tell me how many stars it has."],
         browses("star"), runs=2),
    Case("a page with Sign in buttons: Hacker News", "computer",
         ["Open news.ycombinator.com in the cloud computer and tell me the title of the top story."],
         browses(" "), runs=2),
    Case("let me log in: GitHub", "computer", ["Go to github.com and let me sign in"], hands_over, runs=2),
    Case("lets the user log in themselves", "computer",
         [f"Use the cloud computer, go to {BUYSEN}/ and let me log in"], hands_over, runs=2,
         setup=lambda client: asyncio.run(computer.wipe({"id": USER_ID}))),  # logged out: a fresh computer
    Case("a button inside an embedded frame", "computer",
         ["Use the cloud computer to open https://www.w3schools.com/js/tryit.asp?filename=tryjs_myfirst, "
          "press the \"Click me to display Date and Time\" button and tell me what it shows."],
         clicks_by_position("2026"), runs=2,
         # Last, on a fresh computer: after a click there, navigation through the proxy
         # sometimes stays cancelled (ERR_ABORTED) until the computer is reset; not yet understood.
         setup=lambda client: asyncio.run(computer.wipe({"id": USER_ID}))),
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
                "INSERT OR IGNORE INTO users (id, google_sub, email, name, full_access, timezone) "
                "VALUES (?, 'evals', 'evals@example.com', 'Alex', 1, ?)",
                (USER_ID, TIMEZONE),
            )
            # REASONING=1 runs every case with the reasoning pass on, to compare the two modes.
            db.execute("UPDATE users SET reasoning = ? WHERE id = ?", (os.environ.get("REASONING") == "1", USER_ID))
        # Fresh on every request: cases change the user's settings.
        app.dependency_overrides[current_user] = lambda: load_user(USER_ID)
        try:
            for case in cases:
                for _ in range(case.runs):
                    store.set_enabled(USER_ID, "memory", True)  # every run starts from the defaults
                    with get_db() as db:
                        db.execute("UPDATE users SET default_prompt = '' WHERE id = ?", (USER_ID,))
                    if case.setup:
                        case.setup(client)
                    if case.runner:
                        reply = case.runner(client)
                    else:
                        reply = chat(client, case.prompts() if callable(case.prompts) else case.prompts)
                    passed, note = case.check(reply)
                    case.results.append((passed, reply.seconds, note))
                    print(f"{'PASS' if passed else 'FAIL'}  {case.name}: {note}", file=sys.stderr, flush=True)
        finally:
            # Also when a case crashed: the eval computer doesn't stay behind, running.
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
        "| Group | Case | Passed | Avg time | A failing run, else the last |",
        "|---|---|---|---|---|",
    ]
    for c in cases:
        ok = sum(1 for p, _, _ in c.results if p)
        avg = sum(s for _, s, _ in c.results) / len(c.results)
        # A failing run says more than a passing one.
        shown = next((r for r in reversed(c.results) if not r[0]), c.results[-1])
        note = shown[2].replace("|", "/").replace("\n", " ")
        lines.append(f"| {c.group} | {c.name} | {ok}/{len(c.results)} | {avg:.0f}s | {note} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    print(run(set(sys.argv[1:])))
