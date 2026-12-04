import asyncio

from app.llm import GpuGate


def test_gate_runs_queues_then_refuses():
    async def scenario():
        gate = GpuGate(max_parallel=1, max_waiting=1)
        release = asyncio.Event()

        async def hold():
            async with gate.slot():
                await release.wait()

        first = asyncio.create_task(hold())
        await asyncio.sleep(0)
        assert gate.must_wait() and not gate.is_full()  # one running: the next must queue

        second = asyncio.create_task(hold())
        await asyncio.sleep(0)
        assert gate.is_full()  # one running + one waiting: refuse the rest

        release.set()
        await asyncio.gather(first, second)
        assert not gate.must_wait() and not gate.is_full()

    asyncio.run(scenario())
