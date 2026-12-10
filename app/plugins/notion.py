"""Notion tools: search, read and write pages the user shared with the integration."""

import httpx

from app.plugins.oauth import access_token
from app.tools.base import Tool

API = "https://api.notion.com/v1"
VERSION = "2022-06-28"  # Notion pins behaviour to an API version sent with every call
PAGE_CHARS = 8_000


async def _notion(user: dict, method: str, path: str, **kwargs) -> dict:
    token = await access_token(user["id"], "notion", "notion")
    headers = {"Authorization": f"Bearer {token}", "Notion-Version": VERSION}
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.request(method, f"{API}{path}", headers=headers, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(f"Notion said: {resp.json().get('message', resp.status_code)}")
    return resp.json()


def _plain(rich_text: list) -> str:
    return "".join(part.get("plain_text", "") for part in rich_text)


def _title(page: dict) -> str:
    for prop in page.get("properties", {}).values():
        if prop.get("type") == "title":
            return _plain(prop["title"]) or "Untitled"
    return "Untitled"


async def notion_search(user: dict, query: str = "") -> str:
    data = await _notion(
        user, "POST", "/search",
        json={"query": query, "filter": {"property": "object", "value": "page"}, "page_size": 15},
    )
    return "\n".join(f"- {_title(p)} [id: {p['id']}]" for p in data["results"]) or "No pages found."


async def notion_read_page(user: dict, page_id: str) -> str:
    data = await _notion(user, "GET", f"/blocks/{page_id}/children", params={"page_size": 100})
    lines = []
    for block in data["results"]:
        content = block.get(block["type"], {})
        if "rich_text" in content:
            text = _plain(content["rich_text"])
            prefix = {"heading_1": "# ", "heading_2": "## ", "heading_3": "### ",
                      "bulleted_list_item": "- ", "numbered_list_item": "1. ", "to_do": "[ ] "}
            lines.append(prefix.get(block["type"], "") + text)
    text = "\n".join(lines) or "(empty page)"
    return text[:PAGE_CHARS]


MAX_BLOCKS = 100         # Notion takes at most this many blocks in one call
MAX_BLOCK_CHARS = 2000   # ...and this many characters in one paragraph


async def notion_create_page(user: dict, parent_page_id: str, title: str, content: str = "") -> str:
    lines = [line for line in content.split("\n") if line.strip()]
    # The user approved this text, all of it. If it doesn't fit, nothing is created:
    # a page that quietly lost its end would be reported as "Created".
    if len(lines) > MAX_BLOCKS:
        return (f"Not created: {len(lines)} paragraphs, and a page takes at most {MAX_BLOCKS} here. "
                "Shorten it or split it into several pages.")
    if long := next((line for line in lines if len(line) > MAX_BLOCK_CHARS), None):
        return (f"Not created: one paragraph is {len(long)} characters long, and the limit is "
                f"{MAX_BLOCK_CHARS}. Break it into shorter paragraphs (one per line).")
    page = await _notion(
        user, "POST", "/pages",
        json={
            "parent": {"page_id": parent_page_id},
            "properties": {"title": {"title": [{"text": {"content": title}}]}},
            "children": [
                {"object": "block", "type": "paragraph",
                 "paragraph": {"rich_text": [{"type": "text", "text": {"content": line}}]}}
                for line in lines
            ],
        },
    )
    return f"Created: {page.get('url')}"


TOOLS = [
    Tool(
        name="notion_search",
        description="Search the user's Notion pages by title. Empty query lists recent pages.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        run=notion_search,
        label=lambda args: "Searching Notion",
    ),
    Tool(
        name="notion_read_page",
        description="Read the text of a Notion page by its id (from notion_search).",
        parameters={"type": "object", "properties": {"page_id": {"type": "string"}}, "required": ["page_id"]},
        run=notion_read_page,
        label=lambda args: "Reading a Notion page",
    ),
    Tool(
        name="notion_create_page",
        description=(
            "Create a Notion page inside another page. Content is plain text, one paragraph per line: "
            "at most 100 paragraphs of at most 2,000 characters each."
        ),
        parameters={
            "type": "object",
            "properties": {
                "parent_page_id": {"type": "string"},
                "title": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["parent_page_id", "title"],
        },
        run=notion_create_page,
        label=lambda args: f"Creating the Notion page “{args.get('title', '')}”",
        risky=True,
    ),
]
