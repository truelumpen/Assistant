"""Talking to the model through Ollama, and sharing the one GPU between users."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, contextmanager

import httpx

from app.config import settings


class Busy(RuntimeError):
    """Every place is taken: as many replies as the server will run and queue."""


class GpuGate:
    """Lets `max_parallel` replies generate at once, lets `max_waiting` more be
    under way, and refuses the rest.

    A reply takes a place for as long as it lasts (`place`), and inside it a GPU
    slot for each round of generating (`slot`). The place is what's counted and
    refused: taking it checks and counts in one step, with nothing in between for
    another request to slip through. A reply that has its place is never refused
    a later round: it only waits its turn.

    Refusing early is what keeps the server alive under load: every reply under
    way holds an open connection, so their number must have an end.
    """

    def __init__(self, max_parallel: int, max_waiting: int):
        self._slots = asyncio.Semaphore(max_parallel)
        self._capacity = max_parallel + max_waiting
        self._inside = 0  # replies holding a place

    def is_full(self) -> bool:
        return self._inside >= self._capacity

    def must_wait(self) -> bool:
        return self._slots.locked()

    def enter(self) -> None:
        if self._inside >= self._capacity:
            raise Busy("High usage right now. Try again in a minute.")
        self._inside += 1

    def leave(self) -> None:
        self._inside -= 1

    @contextmanager
    def place(self):
        self.enter()
        try:
            yield
        finally:
            self.leave()  # also when the reply is cancelled or fails

    @asynccontextmanager
    async def slot(self):
        async with self._slots:
            yield


gate = GpuGate(settings.max_parallel, settings.max_waiting)


_capabilities: list[str] | None = None


async def supports_vision() -> bool:
    """Whether the model can read images. Asked once, then remembered."""
    global _capabilities
    if _capabilities is None:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(f"{settings.ollama_url}/api/show", json={"model": settings.model})
            resp.raise_for_status()
        _capabilities = resp.json().get("capabilities", [])
    return "vision" in _capabilities


class ModelOutputError(RuntimeError):
    """Ollama couldn't parse what the model wrote (usually a malformed tool call).
    The model is fine; asking again normally works."""


class ReplyCutOff(RuntimeError):
    """The stream ended before Ollama said the reply was done: it restarted, or
    the connection dropped. What arrived is half a reply, not a short one."""


# Qwen's suggested settings for answers without the reasoning pass. The model's
# own defaults (temperature 1, presence penalty 1.5) made it stop and describe
# actions instead of taking them in 4 of 20 test runs; these did so in none.
SAMPLING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 0}


async def stream_chat(
    messages: list[dict], tools: list[dict], think: bool = False
) -> AsyncIterator[tuple[str, object]]:
    """Yields ("text", str) as the reply is generated, ("tool_call", dict) when the
    model asks to use a tool (Ollama sends each call whole, in one chunk), and
    ("done", dict) at the end.

    With `think` the model reasons before it answers. That reasoning arrives in a
    field of its own, which is not read here: it is never shown and never sent
    back, so it costs time but no room in later prompts."""
    payload = {
        "model": settings.model,
        "messages": messages,
        "tools": tools,
        "stream": True,
        "think": think,  # off by default: the reasoning pass makes every step slower
        "options": {"num_ctx": settings.num_ctx, **SAMPLING},
    }
    # Generous read timeout: a cold model can take a while to load into VRAM.
    timeout = httpx.Timeout(10, read=300)
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream("POST", f"{settings.ollama_url}/api/chat", json=payload) as resp:
            if resp.status_code == 500:
                # A tool call garbled in its first tokens comes as an error response,
                # before any streaming starts. Same problem as below, so same handling.
                error = (await resp.aread()).decode(errors="replace")
                if "XML syntax error" in error or "tool call" in error:
                    raise ModelOutputError(error)
            resp.raise_for_status()
            # Ollama streams one JSON object per line.
            async for line in resp.aiter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                if "error" in chunk:
                    raise ModelOutputError(chunk["error"])
                message = chunk.get("message", {})
                if text := message.get("content"):
                    yield "text", text
                for call in message.get("tool_calls") or []:
                    yield "tool_call", call["function"]
                if chunk.get("done"):
                    # How the reply ended ("length": the context was full) and what the
                    # prompt really cost, which the agent's token estimate learns from.
                    yield "done", {"reason": chunk.get("done_reason"), "prompt_tokens": chunk.get("prompt_eval_count")}
                    return
            raise ReplyCutOff("the reply stopped before its end")
