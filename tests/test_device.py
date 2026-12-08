"""My computer: pairing the bridge, its token, and jobs going back and forth."""

import asyncio

import pytest

from app.plugins import device


def read_events(resp) -> list[dict]:
    import json
    return [json.loads(line[6:]) for line in resp.text.split("\n\n") if line.startswith("data: ")]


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


def test_offline_bridge_gives_the_model_a_clear_message(monkeypatch):
    monkeypatch.setattr(device, "RECONNECT_WAIT", 0)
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


def test_a_blind_click_gets_a_screenshot_and_no_approval(client, alice, fake_model, monkeypatch):
    """The model clicks without having looked: it's shown the screen instead,
    nothing is clicked, and the user isn't asked to approve anything."""
    from app import agent, llm

    async def vision():
        return True

    async def online(user_id):
        return True

    jobs = []

    async def fake_job(user, job, timeout=150):
        jobs.append(job["action"])
        return {"output": "The screen.", "image": "aW1n"}

    monkeypatch.setattr(llm, "supports_vision", vision)
    monkeypatch.setattr(device, "run_job", fake_job)
    monkeypatch.setattr(agent.catalog, "groups_for", lambda user: {"test": list({t.name: t for t in device.TOOLS}.values())})
    device._last_look.clear()

    fake_model.rounds = [[{"name": "device_click", "arguments": {"x": 10, "y": 10}}], ["Let me look again"]]
    chat = client.post("/api/chats").json()
    events = read_events(client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Click it"}))
    assert jobs == ["screenshot"]
    assert not [e for e in events if e["type"] == "approval"]
    assert "Nothing was done yet" in fake_model.seen[1][-1]["content"]
    assert fake_model.seen[1][-1]["images"] == ["aW1n"]


def test_a_bridge_reconnecting_after_a_restart_still_gets_the_job():
    async def scenario():
        async def late_bridge():
            await asyncio.sleep(0.7)  # still finishing its poll with the old server
            job = await device.next_job(1)
            device.finish_job(1, job["id"], {"output": "", "exit_code": 0})
        waiting = asyncio.create_task(late_bridge())
        result = await device.device_run({"id": 1}, "true")
        await waiting
        return result

    assert asyncio.run(scenario()) == "Exit code: 0\n"


@pytest.mark.parametrize("value, expected", [
    (500, 500), ("750", 750), ("[750, 839]", 794), ([750, 839], 794), (1200, 1000), (-5, 0), (33.6, 34),
])
def test_positions_are_made_safe(value, expected):
    assert device.spot(value) == expected


def test_a_position_without_numbers_is_refused():
    with pytest.raises(ValueError, match="0 to 1000"):
        device.spot("the red one")
