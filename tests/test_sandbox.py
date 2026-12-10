"""The cloud computer's own code (sandbox/), as far as it runs without Docker and
a browser: its shell runner, and the manager's disk limit with Docker faked."""

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import pytest

SANDBOX = Path(__file__).parents[1] / "sandbox"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shell = load("sandbox_shell", SANDBOX / "computer" / "shell.py")


def test_shell_output_and_exit_code(tmp_path):
    result = asyncio.run(shell.run_shell("echo hello; exit 3", 10, 8000, str(tmp_path)))
    assert result == {"exit_code": 3, "output": "hello\n"}


def test_shell_flood_is_cut_as_it_arrives(tmp_path, monkeypatch):
    kept = []
    real_add = shell.Clip.add

    def add(self, data):
        real_add(self, data)
        kept.append(len(self.head) + len(self.tail))

    monkeypatch.setattr(shell.Clip, "add", add)
    command = "echo START; head -c 5000000 /dev/zero | tr '\\0' x; echo; echo END"
    result = asyncio.run(shell.run_shell(command, 30, 8000, str(tmp_path)))
    assert result["exit_code"] == 0 and max(kept) <= 8000
    assert result["output"].startswith("START\n") and result["output"].endswith("END\n")
    assert "bytes of output cut" in result["output"]


def test_shell_timeout_stops_the_whole_group(tmp_path):
    marker = tmp_path / "child-survived.txt"
    result = asyncio.run(shell.run_shell(f"echo begun; (sleep 0.4; echo x > '{marker}') & wait", 0.1, 8000, str(tmp_path)))
    assert result["exit_code"] is None and "Stopped after 0.1s" in result["output"] and "begun" in result["output"]

    async def later():
        await asyncio.sleep(0.6)
    asyncio.run(later())
    assert not marker.exists()


def test_shell_dropped_request_stops_the_command(tmp_path):
    marker = tmp_path / "child-survived.txt"

    async def scenario():
        task = asyncio.create_task(shell.run_shell(f"(sleep 0.4; echo x > '{marker}') & wait", 30, 8000, str(tmp_path)))
        await asyncio.sleep(0.1)
        task.cancel()  # the app gave up on the call (the reply was stopped)
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.6)

    asyncio.run(scenario())
    assert not marker.exists()


# ---------- The manager's disk limit ----------


class FakeContainer:
    def __init__(self, user_id: int):
        self.labels = {"assistant.computer": str(user_id)}
        self.name = f"assistant-computer-{user_id}"
        self.stopped = False

    def stop(self, timeout=None):
        self.stopped = True


@pytest.fixture
def manager(monkeypatch):
    """manager.py with a stand-in for the Docker client."""
    fake = types.SimpleNamespace(volumes=[], containers_running=[])
    client = types.SimpleNamespace(
        df=lambda: {"Volumes": fake.volumes},
        containers=types.SimpleNamespace(list=lambda filters=None: [c for c in fake.containers_running if not c.stopped]),
    )
    docker = types.ModuleType("docker")
    docker.from_env = lambda: client
    docker.errors = types.SimpleNamespace(NotFound=KeyError)
    monkeypatch.setitem(sys.modules, "docker", docker)
    for key, value in {"MANAGER_TOKEN": "t" * 40, "COMPUTER_NETWORK": "n", "PROXY_URL": "http://p", "COMPUTER_DISK_MB": "1"}.items():
        monkeypatch.setenv(key, value)
    module = load("sandbox_manager", SANDBOX / "manager" / "manager.py")
    module.fake = fake
    return module


def test_a_computer_over_its_disk_limit_is_stopped_until_reset(manager):
    from fastapi import HTTPException

    mb = 1024 * 1024
    greedy, modest = FakeContainer(7), FakeContainer(8)
    manager.fake.containers_running = [greedy, modest]
    manager.fake.volumes = [
        {"Name": "assistant-computer-home-7", "UsageData": {"Size": 3 * mb}},
        {"Name": "assistant-computer-home-8", "UsageData": {"Size": mb // 2}},
        {"Name": "assistant-data", "UsageData": {"Size": 900 * mb}},  # not a computer's: none of our business
    ]
    manager.check_disks()
    assert greedy.stopped and not modest.stopped and manager.full == {7}

    with pytest.raises(HTTPException) as refused:  # and it isn't started again
        asyncio.run(manager.ensure(7))
    assert refused.value.status_code == 507

    manager.fake.volumes = manager.fake.volumes[1:]  # Reset deleted the volume
    manager.check_disks()
    assert manager.full == set()
