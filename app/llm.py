"""Talking to the model through Ollama, and sharing the one GPU between users."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx

from app.config import settings


class GpuGate:
    """Lets `max_parallel` replies run at once, queues `max_waiting` more, refuses the rest.

    Refusing early is what keeps the server alive under load: every queued
    request holds an open connection, so the queue must have an end.
    """

    def __init__(self, max_parallel: int, max_waiting: int):
        self._slots = asyncio.Semaphore(max_parallel)
        self._capacity = max_parallel + max_waiting
        self._inside = 0  # running + waiting

    def is_full(self) -> bool:
        return self._inside >= self._capacity

    def must_wait(self) -> bool:
        return self._slots.locked()

    @asynccontextmanager
    async def slot(self):
        self._inside += 1
        try:
            async with self._slots:
                yield
        finally:
            self._inside -= 1


gate = GpuGate(settings.max_parallel, settings.max_waiting)


async def stream_chat(messages: list[dict]) -> AsyncIterator[str]:
    """Yields the reply piece by piece as Ollama generates it."""
    payload = {
        "model": settings.model,
        "messages": messages,
        "stream": True,
        "think": False,  # skip the hidden reasoning pass: faster replies
    }
    # Generous read timeout: a cold model can take a while to load into VRAM.
    timeout = httpx.Timeout(10, read=300)
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream("POST", f"{settings.ollama_url}/api/chat", json=payload) as resp:
            resp.raise_for_status()
            # Ollama streams one JSON object per line.
            async for line in resp.aiter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                if "error" in chunk:
                    raise RuntimeError(chunk["error"])
                if text := chunk.get("message", {}).get("content"):
                    yield text
