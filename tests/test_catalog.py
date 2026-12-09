import asyncio

import pytest

from app import agent, catalog
from app.plugins import registry


@pytest.fixture
def everything_on(monkeypatch):
    """Every plugin's tools, as for a user who switched them all on."""
    monkeypatch.setattr(catalog, "groups_for", lambda user: {p.id: list(p.tools) for p in registry.PLUGINS.values()})


def loaded(request: str, earlier: list[dict] | None = None, browsing: bool = False) -> set[str]:
    messages = [{"role": "system", "content": "rules"}, *(earlier or []), {"role": "user", "content": request}]
    return catalog.Toolbox({"id": 1}, messages, browsing).loaded


@pytest.mark.parametrize("request_, expected", [
    ("Remind me to drive to the grocery store on Saturday morning", {"tasks", "maps"}),
    ("What's the capital of Peru?", set()),
    ("How do I get there from Union Station?", {"maps"}),
    ("Show me Navy Pier.", {"maps"}),
    ("Log in to my account on buysen.com and order more coffee", {"computer"}),
    ("Every weekday at 8 send me the news", {"tasks"}),
    ("Open my Downloads folder", {"device"}),
    ("List the open issues in my repo", {"github"}),
])
def test_a_requests_words_load_the_plugins_it_needs(everything_on, request_, expected):
    always = {"web", "memory"}
    assert loaded(request_) == always | expected


def test_go_on_keeps_the_plugins_the_last_reply_used(everything_on):
    earlier = [
        {"role": "user", "content": "Open example.org in the browser"},
        {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "browser_open", "arguments": {}}}]},
        {"role": "tool", "tool_name": "browser_open", "content": "URL: x"},
        {"role": "assistant", "content": "Let me click:"},
    ]
    assert "computer" in loaded("go on", earlier)


def test_the_catalog_lists_what_isnt_loaded_and_loads_it(everything_on):
    box = catalog.Toolbox({"id": 1}, [{"role": "user", "content": "hi"}])
    tools = box.tools()
    assert "show_map" not in tools and "browser_open" not in tools
    assert "- maps: places, addresses, routes" in tools["use_tools"].description
    result = asyncio.run(tools["use_tools"].run({"id": 1}, toolbox="maps"))
    assert result.startswith("Loaded: show_map.")
    assert "show_map" in box.tools()


def test_loaded_plugins_bring_their_guides_into_the_system_prompt(everything_on):
    messages = [{"role": "system", "content": f"Rules:\n{catalog.GUIDES}\n- Be honest."},
                {"role": "user", "content": "Buy it on shop.com"}]
    catalog.add_guides(messages, catalog.Toolbox({"id": 1}, messages))
    prompt = messages[0]["content"]
    assert "browser_ tools of your cloud computer" in prompt and "use schedule_task" not in prompt
    assert "load with use_tools when a task needs them: tasks (reminders" in prompt and catalog.GUIDES not in prompt


def test_fewer_tools_reach_the_model_for_a_plain_question(everything_on):
    box = catalog.Toolbox({"id": 1}, [{"role": "user", "content": "What's the capital of Peru?"}])
    assert len(box.tools()) <= 5


def test_a_long_task_keeps_its_latest_steps_whole_and_its_request(monkeypatch):
    monkeypatch.setattr(agent, "CONTEXT_BUDGET", 3000)
    page = "y" * 2400  # 800 tokens
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "Do the quiz, code QX-1"}]
    for i in range(12):
        messages += [
            {"role": "assistant", "content": f"Step {i}. " + "thinking " * 60, "tool_calls": [{"function": {"name": "click", "arguments": {"n": i}}}]},
            {"role": "tool", "tool_name": "click", "content": f"result {i} " + page},
        ]
    agent.collect_garbage(messages, [])
    assert messages[1]["content"] == "Do the quiz, code QX-1"
    assert sum(map(agent.tokens, messages)) <= 3000
    assert len(messages) == 26  # nothing dropped: older steps shrank instead
    assert messages[-1]["content"].startswith("result 11")

    monkeypatch.setattr(agent, "CONTEXT_BUDGET", 1000)
    agent.collect_garbage(messages, [])
    assert messages[1]["content"] == "Do the quiz, code QX-1"
    assert sum(map(agent.tokens, messages)) <= 1000
    assert "earlier steps of this task were removed" in messages[2]["content"]
    assert messages[3]["role"] == "assistant" and messages[-1]["content"].startswith("result 11")


def test_a_browsing_request_gets_the_browser_not_the_terminal(client, alice, fake_model, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "computer_manager_url", "http://manager")
    chat = client.post("/api/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Using cloud computer open LinkedIn.com"})
    assert "browser_open" in fake_model.tool_names[-1] and "run_command" not in fake_model.tool_names[-1]
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "On the cloud computer run the command ls"})
    assert "run_command" in fake_model.tool_names[-1]
