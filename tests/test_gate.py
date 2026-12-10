import asyncio

import pytest

from app import llm
from app.llm import Busy, GpuGate


def test_gate_runs_queues_then_refuses():
    async def scenario():
        gate = GpuGate(max_parallel=1, max_waiting=1)
        release = asyncio.Event()
        refused = []

        async def reply():
            try:
                with gate.place():
                    async with gate.slot():
                        await release.wait()
            except Busy:
                refused.append(1)

        replies = [asyncio.create_task(reply()) for _ in range(5)]
        await asyncio.sleep(0)
        # One generating, one waiting its turn; the other three were turned away at the door.
        assert gate.must_wait() and gate.is_full() and len(refused) == 3

        release.set()
        await asyncio.gather(*replies)
        assert not gate.must_wait() and not gate.is_full()

    asyncio.run(scenario())


def test_a_reply_with_a_place_is_never_refused_a_later_round():
    async def scenario():
        gate = GpuGate(max_parallel=1, max_waiting=0)
        with gate.place():
            for _ in range(3):  # round after round, while the gate counts as full
                assert gate.is_full()
                async with gate.slot():
                    pass
        assert not gate.is_full()

    asyncio.run(scenario())


def test_a_cancelled_reply_gives_its_place_back():
    async def scenario():
        gate = GpuGate(max_parallel=1, max_waiting=0)

        async def reply():
            with gate.place():
                async with gate.slot():
                    await asyncio.sleep(60)

        task = asyncio.create_task(reply())
        await asyncio.sleep(0)
        assert gate.is_full()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not gate.is_full() and not gate.must_wait()

    asyncio.run(scenario())


def test_a_request_that_loses_the_race_for_the_last_place_saves_nothing(client, alice, fake_model, monkeypatch):
    """The route's early check passes for both; the second finds no place when its stream starts."""
    chat = client.post("/api/chats").json()
    monkeypatch.setattr(llm, "gate", GpuGate(max_parallel=1, max_waiting=0))
    llm.gate.enter()  # someone else's reply got in between the check and the stream
    monkeypatch.setattr(llm.gate, "is_full", lambda: False)  # ...after the route had looked

    resp = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi"})

    assert "High usage" in resp.text and fake_model.seen == []
    assert client.get(f"/api/chats/{chat['id']}/messages").json() == []
