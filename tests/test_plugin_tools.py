"""The account plugins' tools, against fake API responses shaped like the real ones."""

import asyncio
import base64

import httpx
import pytest

from app.plugins import github, notion


@pytest.fixture
def fake_api(monkeypatch):
    """Answers every outgoing HTTP call from a {(method, url-suffix): response} table."""
    calls = []
    routes = {}

    def handler(request: httpx.Request):
        calls.append(request)
        for (method, suffix), body in routes.items():
            if request.method == method and request.url.path.endswith(suffix):
                if isinstance(body, str):  # a file's own content, not JSON
                    return httpx.Response(200, text=body)
                return httpx.Response(200, json=body)
        return httpx.Response(404, json={"message": "not found"})

    real = httpx.AsyncClient
    for module in (github, notion):
        monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def token(user_id, plugin_id, provider):
        return "test-token"

    for module in (github, notion):
        monkeypatch.setattr(module, "access_token", token)
    return routes, calls


USER = {"id": 1, "name": "Alice", "email": "alice@example.com"}


def test_github_reads_a_file(fake_api):
    routes, _ = fake_api
    routes[("GET", "/contents/README.md")] = {"content": base64.b64encode(b"# Hello").decode()}
    assert asyncio.run(github.github_read_file(USER, "me/repo", "README.md")) == "# Hello"


def test_notion_reads_blocks_as_markdownish_text(fake_api):
    routes, calls = fake_api
    routes[("GET", "/children")] = {"results": [
        {"type": "heading_1", "heading_1": {"rich_text": [{"plain_text": "Plan"}]}},
        {"type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"plain_text": "Ship it"}]}},
    ]}
    assert asyncio.run(notion.notion_read_page(USER, "p1")) == "# Plan\n- Ship it"
    assert calls[0].headers["notion-version"] == notion.VERSION


def test_notion_refuses_a_page_that_would_lose_text_instead_of_cutting_it(monkeypatch):
    from app.plugins import notion

    sent = []

    async def fake_notion(user, method, path, **kwargs):
        sent.append(kwargs["json"])
        return {"url": "https://notion.example/page"}

    monkeypatch.setattr(notion, "_notion", fake_notion)
    create = lambda content: asyncio.run(notion.notion_create_page({"id": 1}, "parent", "Title", content))  # noqa: E731

    too_long = create("x" * 2001)
    assert too_long.startswith("Not created") and "2001 characters" in too_long
    too_many = create("\n".join(["y"] * 101))
    assert too_many.startswith("Not created") and "101 paragraphs" in too_many
    assert sent == []  # nothing was written: no half page

    assert create("x" * 2000 + "\n\n" + "\n".join(["y"] * 99)) == "Created: https://notion.example/page"
    blocks = sent[0]["children"]
    assert len(blocks) == 100 and len(blocks[0]["paragraph"]["rich_text"][0]["text"]["content"]) == 2000
