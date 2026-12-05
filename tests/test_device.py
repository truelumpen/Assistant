"""My computer: pairing the bridge, its token, and jobs going back and forth."""

import asyncio

import pytest

from app.plugins import device


@pytest.fixture(autouse=True)
def fresh_links():
    device._links.clear()
    device._codes.clear()


def pair_alice(client) -> str:
    """Switches the plugin on as Alice and pairs a bridge; returns its token."""
    command = client.put("/api/plugins/device", json={"enabled": True}).json()["pair_command"]
    code = command.rsplit(" ", 1)[1]
    return client.post("/api/bridge/pair", json={"code": code, "name": "laptop"}).json()["token"]


def test_switching_on_offers_a_pairing_command(client, alice):
    result = client.put("/api/plugins/device", json={"enabled": True}).json()
    assert "/bridge.py" in result["pair_command"] and "assistant-bridge.py pair " in result["pair_command"]


def test_pairing_connects_and_the_code_works_once(client, alice):
    command = client.put("/api/plugins/device", json={"enabled": True}).json()["pair_command"]
    code = command.rsplit(" ", 1)[1]
    assert client.post("/api/bridge/pair", json={"code": code}).status_code == 200
    assert client.post("/api/bridge/pair", json={"code": code}).status_code == 400
    plugin = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "device")
    assert plugin["status"] == "ready" and plugin["enabled"]
    assert plugin["detail"].startswith("Bridge not running")


def test_bridge_needs_a_valid_token(client, alice):
    token = pair_alice(client)
    user_id = token.split(".")[0]
    for bad in ("", "nonsense", f"{user_id}.wrong-secret"):
        assert client.post("/api/bridge/jobs/x", json={}, headers={"Authorization": f"Bearer {bad}"}).status_code == 401
    # Disconnecting on the Plugins page revokes the token at once.
    client.delete("/api/plugins/device/connection")
    assert client.post("/api/bridge/jobs/x", json={}, headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_a_job_goes_to_the_bridge_and_its_result_comes_back():
    user = {"id": 1}

    async def bridge():
        job = await device.next_job(1)  # the long poll
        assert job["type"] == "shell" and job["command"] == "uname"
        device.finish_job(1, job["id"], {"output": "Linux\n", "exit_code": 0})

    async def scenario():
        waiting = asyncio.create_task(bridge())
        await asyncio.sleep(0)  # let the bridge start polling
        result = await device.device_run(user, "uname")
        await waiting
        return result

    assert asyncio.run(scenario()) == "Exit code: 0\nLinux\n"


def test_offline_bridge_gives_the_model_a_clear_message():
    with pytest.raises(RuntimeError, match="isn't connected"):
        asyncio.run(device.device_run({"id": 1}, "ls"))


def test_bridge_errors_reach_the_model():
    async def scenario():
        async def bridge():
            job = await device.next_job(1)
            device.finish_job(1, job["id"], {"error": "No such file: ~/nope"})
        waiting = asyncio.create_task(bridge())
        await asyncio.sleep(0)
        try:
            await device.device_read_file({"id": 1}, "~/nope")
        finally:
            await waiting

    with pytest.raises(RuntimeError, match="No such file"):
        asyncio.run(scenario())


def test_download_has_this_servers_address(client):
    script = client.get("/bridge.py").text
    assert "{{SERVER}}" not in script and 'SERVER = os.environ.get("ASSISTANT_SERVER", "http' in script
