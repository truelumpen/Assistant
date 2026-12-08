"""Web tools: search through SearXNG, and read a page as plain text."""

import asyncio
import ipaddress
from urllib.parse import urljoin, urlsplit

import httpx
import trafilatura

from app.config import settings
from app.tools.base import Tool

RESULTS = 5
PAGE_CHARS = 8_000  # enough to answer from, small enough to leave room in the context
MAX_DOWNLOAD = 3_000_000  # bytes
MAX_REDIRECTS = 5
# IPv6 addresses that stand for IPv4 ones on networks with a NAT64 gateway:
# 64:ff9b::7f00:1 is 127.0.0.1 there, yet counts as a global address.
NAT64 = ipaddress.ip_network("64:ff9b::/96")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; AssistantBot/0.1)"}


async def web_search(user: dict, query: str) -> str:
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{settings.searxng_url}/search", params={"q": query, "format": "json"}
        )
        resp.raise_for_status()
    results = resp.json()["results"][:RESULTS]
    if not results:
        return "No results."
    return "\n\n".join(
        f"{i}. {r['title']}\n{r['url']}\n{r.get('content', '')}" for i, r in enumerate(results, 1)
    )


async def public_address(host: str) -> str | None:
    """An address to connect to, only if every address the host resolves to is
    on the public internet; otherwise None.

    Without this check anyone with an account could make the server fetch
    localhost or the home network: Ollama, the router, other services. The
    caller connects to this very address: resolving the name again could give a
    private one (DNS rebinding).
    """
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except OSError:
        return None
    addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    if not addresses or not all(a.is_global and a not in NAT64 for a in addresses):
        return None
    return str(addresses[0])


async def is_public(host: str) -> bool:
    return await public_address(host) is not None


def pinned(url: str, address: str) -> tuple[str, dict, dict]:
    """The request for url, sent to the checked address: (url, headers, extensions).
    The Host header and the TLS name stay the site's, so https still checks its certificate."""
    parts = urlsplit(url)
    ip = f"[{address}]" if ":" in address else address
    netloc = f"{ip}:{parts.port}" if parts.port else ip
    return parts._replace(netloc=netloc).geturl(), {"Host": parts.netloc.rpartition("@")[2]}, \
        {"sni_hostname": parts.hostname}


async def open_page(user: dict, url: str) -> str:
    async with httpx.AsyncClient(timeout=15, headers=HEADERS) as client:
        # Redirects are followed by hand so every hop gets the public-address check.
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                return "Error: only http(s) links can be opened."
            address = await public_address(parts.hostname)
            if address is None:
                return "Error: that address is not on the public internet."

            target, host, extensions = pinned(url, address)
            async with client.stream("GET", target, headers=host, extensions=extensions) as resp:
                if resp.is_redirect:
                    url = urljoin(url, resp.headers["location"])
                    continue
                resp.raise_for_status()
                kind = resp.headers.get("content-type", "")
                if not kind.startswith(("text/html", "text/plain")):
                    return f"Error: this link is not a web page ({kind or 'unknown type'})."
                body = b""
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_DOWNLOAD:
                        break
                html = body.decode(resp.encoding or "utf-8", errors="replace")
                break
        else:
            return "Error: too many redirects."

    # Pull the article text out of the page; CPU work, so off the event loop.
    text = await asyncio.to_thread(trafilatura.extract, html) or ""
    if not text:
        return "Error: no readable text on this page."
    if len(text) > PAGE_CHARS:
        text = text[:PAGE_CHARS] + "\n\n[page cut off here]"
    return text


TOOLS = [
    Tool(
        name="web_search",
        description=(
            "Search the web. Returns titles, links and short snippets. "
            "Use it for current events, facts you are unsure of, or anything after your training data."
        ),
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "What to search for"}},
            "required": ["query"],
        },
        run=web_search,
        label=lambda args: f"Searching the web for “{args.get('query', '')}”",
    ),
    Tool(
        name="open_page",
        description=(
            "Open a web page and read its main text. "
            "Use it after web_search when the snippets are not enough, or when the user gives a link."
        ),
        parameters={
            "type": "object",
            "properties": {"url": {"type": "string", "description": "Full http(s) URL"}},
            "required": ["url"],
        },
        run=open_page,
        label=lambda args: f"Reading {urlsplit(args.get('url', '')).hostname or 'a page'}",
    ),
]
