"""The cloud computer plugin, app side: its tools and its live-view routes.
The manager and computer themselves are tested by running them (see README)."""

import asyncio

import httpx
import pytest

from app.config import settings
from app.plugins import computer


@pytest.fixture
def fake_manager(monkeypatch):
    """Stands in for the computer manager; records each request."""
    calls = []

    def handler(request: httpx.Request):
        calls.append(request)
        if request.url.path.endswith("/shell"):
            return httpx.Response(200, json={"exit_code": 0, "output": "hello\n"})
        if request.url.path.endswith("/browser/click"):
            return httpx.Response(200, json={"ok": False, "text": "Error: [9] isn't on the page any more."})
        if request.url.path.endswith(("/browser/mouse", "/browser/keys", "/browser/screenshot")):
            return httpx.Response(200, json={"ok": True, "text": "URL: https://example.com/\nlong page text", "image": "AAA"})
        return httpx.Response(200, json={"ok": True, "text": "URL: https://example.com/"})

    real = httpx.AsyncClient
    monkeypatch.setattr(computer.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    monkeypatch.setattr(settings, "manager_token", "secret")
    return calls


USER = {"id": 7}


def test_tools_reach_this_users_computer_with_the_token(fake_manager):
    text = asyncio.run(computer.browser_open(USER, "example.com"))
    assert text.startswith("URL: https://example.com/")
    request = fake_manager[0]
    assert str(request.url) == "http://manager/computers/7/browser/open"
    assert request.headers["X-Manager-Token"] == "secret"


def test_browser_errors_go_back_to_the_model(fake_manager):
    with pytest.raises(RuntimeError, match="isn't on the page any more"):
        asyncio.run(computer.browser_click(USER, 9))


def test_run_command_reports_exit_code(fake_manager):
    assert asyncio.run(computer.run_command(USER, "echo hello")) == "Exit code: 0\nhello\n"


def test_live_view_needs_a_computer_on_this_server(client, alice, monkeypatch):
    monkeypatch.setattr(settings, "computer_manager_url", "")
    assert client.get("/api/computer/view").status_code == 403
    assert client.post("/api/computer/input", json={"kind": "key", "key": "Enter"}).status_code == 403


def test_the_cloud_computer_is_built_in_when_the_server_runs_one(client, alice, monkeypatch):
    from app.plugins.registry import tools_for

    monkeypatch.setattr(settings, "computer_manager_url", "")
    assert "browser_open" not in tools_for(alice) and not client.get("/api/me").json()["computer"]
    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    assert "browser_open" in tools_for(alice) and client.get("/api/me").json()["computer"]
    # Not on the Plugins page, and it can't be switched off.
    assert "computer" not in {p["id"] for p in client.get("/api/plugins").json()["plugins"]}
    assert client.put("/api/plugins/computer", json={"enabled": False}).status_code == 404
    assert "browser_open" in tools_for(alice)


def turn(*results: dict) -> dict:
    """USER, inside a reply that got these tool results and is now making its next call."""
    messages = [{"role": "user", "content": "Do it"}]
    for result in results:
        messages += [{"role": "assistant", "content": ""}, {"role": "tool", **result}]
    return {**USER, "turn": "this-reply", "messages": [*messages, {"role": "assistant", "content": ""}]}


def test_a_mouse_click_needs_a_fresh_look_then_returns_a_screenshot(fake_manager):
    import json
    held = asyncio.run(computer.look_first(turn(), {"x": 500, "y": 500}))
    assert "Nothing was clicked yet" in held.text and held.images == ["AAA"]
    looked = turn({"tool_name": "browser_click_at", "content": held.text, "images": held.images})
    assert asyncio.run(computer.look_first(looked, {"x": 500, "y": 500})) is None  # it has the screenshot in front of it
    seen = asyncio.run(computer.browser_click_at(looked, "[480, 520]", 300))
    request = fake_manager[-1]
    assert request.url.path == "/computers/7/browser/mouse"
    assert json.loads(request.content) == {"x": 500, "y": 300, "double": False}
    assert seen.images == ["AAA"] and "long page text" not in seen.text


SHOT = {"tool_name": "browser_screenshot", "content": "Here is the browser now.", "images": ["AAA"]}


def blind(user: dict) -> bool:
    """Whether a click by position would be held back for a screenshot first."""
    return asyncio.run(computer.look_first(user, {})) is not None


def test_a_screenshot_only_counts_for_the_reply_that_has_it_in_front_of_it(fake_manager):
    asyncio.run(computer.browser_screenshot(turn()))
    assert not blind(turn(SHOT))
    # Another chat never saw that picture: while this reply is at it, it can't even look...
    with pytest.raises(RuntimeError, match="another chat"):
        blind({**turn(SHOT), "turn": "another-reply"})
    # ...and afterwards (or in this chat's next message) it has to look for itself.
    computer.let_go(turn())
    assert blind({**turn(SHOT), "turn": "another-reply"})
    computer.let_go({**USER, "turn": "another-reply"})
    # ...and here the picture was dropped from the context (the agent does that once it's acted on).
    asyncio.run(computer.browser_screenshot(turn()))
    assert blind(turn({**SHOT, "images": []}))


def test_a_screenshot_is_stale_once_the_page_may_have_changed(fake_manager):
    for change in (
        lambda: asyncio.run(computer.browser_open(turn(SHOT), "https://example.com/other")),  # the reply navigated
        lambda: computer.take_over(USER["id"], True),                                           # the user took over
        lambda: computer.take_over(USER["id"], False),                                          # ...and handed back
    ):
        computer.take_over(USER["id"], False)
        asyncio.run(computer.browser_screenshot(turn()))
        assert not blind(turn(SHOT))
        change()
        computer.take_over(USER["id"], False)
        assert blind(turn(SHOT))
    # A second call in the same round: the first has already changed the screen.
    asyncio.run(computer.browser_screenshot(turn()))
    same_round = turn(SHOT)
    same_round["messages"].append({"role": "tool", "tool_name": "browser_click_at", "content": "Done.", "images": ["BBB"]})
    assert blind(same_round)


def test_while_the_user_has_taken_over_the_assistant_cannot_touch_the_browser(client, alice, fake_manager, monkeypatch):
    me = {**alice, "turn": "a-reply", "messages": []}
    json_post = lambda path, body: client.post(path, json=body)  # noqa: E731
    # Not taken over: the user's clicks are refused, the assistant's go through.
    assert json_post("/api/computer/input", {"kind": "key", "key": "Enter"}).status_code == 409
    asyncio.run(computer.browser_open(me, "example.com"))

    assert json_post("/api/computer/takeover", {"on": True}).json() == {"taken_over": True}
    before = len(fake_manager)
    for act in (computer.browser_open(me, "example.com"), computer.browser_click_at(me, 1, 1),
                computer.browser_screenshot(me), computer.browser_type(me, 1, "x")):
        with pytest.raises(RuntimeError, match="taken over"):
            asyncio.run(act)
    assert len(fake_manager) == before  # nothing reached the browser
    assert json_post("/api/computer/input", {"kind": "key", "key": "Enter"}).status_code == 200

    assert json_post("/api/computer/takeover", {"on": False}).json() == {"taken_over": False}
    asyncio.run(computer.browser_open(me, "example.com"))  # only after the hand-back

    # A take-over the user walked away from lapses, so a closed tab can't lock the browser for good.
    json_post("/api/computer/takeover", {"on": True})
    monkeypatch.setattr(computer, "TAKEOVER_IDLE", 0)
    asyncio.run(computer.browser_open(me, "example.com"))


def test_two_replies_cannot_drive_the_same_browser_at_once(fake_manager):
    first, second = {**USER, "turn": "chat-one"}, {**USER, "turn": "a-scheduled-task"}
    asyncio.run(computer.browser_open(first, "example.com"))
    with pytest.raises(RuntimeError, match="another chat"):
        asyncio.run(computer.browser_click(second, 1))
    computer.let_go(second)  # letting go of what it never had changes nothing
    with pytest.raises(RuntimeError, match="another chat"):
        asyncio.run(computer.browser_open(second, "example.com"))
    computer.let_go(first)
    asyncio.run(computer.browser_open(second, "example.com"))


@pytest.fixture(autouse=True)
def nobody_at_the_controls():
    for state in (computer._taken, computer._drivers, computer._seen_by):
        state.clear()
