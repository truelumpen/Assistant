"""GitHub tools: the user's repositories, issues and files."""

import base64

import httpx

from app.plugins.oauth import access_token
from app.tools.base import Tool

API = "https://api.github.com"
FILE_CHARS = 8_000


async def _github(user: dict, method: str, path: str, **kwargs):
    token = await access_token(user["id"], "github", "github")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.request(method, f"{API}{path}", headers=headers, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(f"GitHub said: {resp.json().get('message', resp.status_code)}")
    return resp.json()


async def github_repos(user: dict) -> str:
    repos = await _github(user, "GET", "/user/repos", params={"sort": "updated", "per_page": 20})
    return "\n".join(
        f"- {r['full_name']}{' (private)' if r['private'] else ''}: {r.get('description') or ''}"
        for r in repos
    ) or "No repositories."


async def github_issues(user: dict, repo: str, state: str = "open") -> str:
    issues = await _github(user, "GET", f"/repos/{repo}/issues", params={"state": state, "per_page": 20})
    return "\n".join(
        f"- #{i['number']} {i['title']}{' (pull request)' if 'pull_request' in i else ''}"
        for i in issues
    ) or f"No {state} issues."


async def github_read_file(user: dict, repo: str, path: str) -> str:
    item = await _github(user, "GET", f"/repos/{repo}/contents/{path.lstrip('/')}")
    if isinstance(item, list):  # a folder: list what's in it
        return "\n".join(f"- {f['path']}{'/' if f['type'] == 'dir' else ''}" for f in item)
    text = base64.b64decode(item["content"]).decode("utf-8", errors="replace")
    return text[:FILE_CHARS] + ("\n[file cut off here]" if len(text) > FILE_CHARS else "")


async def github_create_issue(user: dict, repo: str, title: str, body: str = "") -> str:
    issue = await _github(user, "POST", f"/repos/{repo}/issues", json={"title": title, "body": body})
    return f"Created: {issue['html_url']}"


REPO = {"type": "string", "description": "owner/name, e.g. octocat/hello-world"}

TOOLS = [
    Tool(
        name="github_repos",
        description="List the user's GitHub repositories, most recently updated first.",
        parameters={"type": "object", "properties": {}},
        run=github_repos,
        label=lambda args: "Looking at your GitHub repositories",
    ),
    Tool(
        name="github_issues",
        description="List issues and pull requests of a GitHub repository.",
        parameters={
            "type": "object",
            "properties": {"repo": REPO, "state": {"type": "string", "enum": ["open", "closed", "all"]}},
            "required": ["repo"],
        },
        run=github_issues,
        label=lambda args: f"Reading issues in {args.get('repo', '')}",
    ),
    Tool(
        name="github_read_file",
        description="Read a file (or list a folder) in a GitHub repository.",
        parameters={
            "type": "object",
            "properties": {"repo": REPO, "path": {"type": "string", "description": "e.g. README.md or src/"}},
            "required": ["repo", "path"],
        },
        run=github_read_file,
        label=lambda args: f"Reading {args.get('path', '')} in {args.get('repo', '')}",
    ),
    Tool(
        name="github_create_issue",
        description="Open a new issue in a GitHub repository.",
        parameters={
            "type": "object",
            "properties": {"repo": REPO, "title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["repo", "title"],
        },
        run=github_create_issue,
        label=lambda args: f"Opening an issue in {args.get('repo', '')}",
        risky=True,
    ),
]
