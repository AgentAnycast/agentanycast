"""Exercise an external multi-turn service over opaque HTTP, outside the task CLI profile."""

import argparse
import asyncio
import json
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from pair_upgrade import prepare, start
from pairing import pair
from private_http import relay, unused_port
from upstream_a2a import server


async def exercise(bundle, command, home, via_relay):
    binary = bundle / "bin/agentanycastd"
    owner, caller = home / "owner", home / "caller"
    log = home / "app.log"
    endpoint_port = unused_port()
    endpoint = f"http://127.0.0.1:{endpoint_port}/history"
    history = [{"guess": 2}, {"guess": 9}, {"guess": 3}]

    async def invoke(method, params, denied=False):
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.post(
                endpoint,
                json={
                    "jsonrpc": "2.0",
                    "id": str(uuid4()),
                    "method": method,
                    "params": params,
                },
            )
        if denied:
            assert response.status_code == 403, response.status_code
            return None
        assert response.status_code == 200 and "result" in response.json(), response.text
        return response.json()["result"]

    async def send(text, original=None, denied=False):
        message = {
            "kind": "message",
            "messageId": str(uuid4()),
            "role": "user",
            "parts": [{"kind": "text", "text": text}],
        }
        if original:
            message.update(
                taskId=original["id"],
                contextId=original["contextId"],
                referenceTaskIds=[original["id"]],
            )
        return await invoke("message/send", {"message": message}, denied)

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(server(command, log, port=8003, name="AgentCarol"))
        circuit = await stack.enter_async_context(
            relay(bundle / "bin/agentanycast-relay" if via_relay else None, home)
        )
        listen = f"/ip4/127.0.0.1/tcp/{unused_port()}"
        transport = ["--relay", circuit] if circuit else ["--listen", listen]
        await prepare(
            bundle,
            "owner",
            owner,
            "--path",
            "/history",
            "--upstream",
            "http://127.0.0.1:8003/a2a/v1",
            *transport,
        )
        identity = await stack.enter_async_context(start(binary, owner, reserve=via_relay))
        await prepare(
            bundle,
            "caller",
            caller,
            "--path",
            "/history",
            "--owner",
            identity if circuit else listen + "/p2p/" + identity,
            "--port",
            endpoint_port,
            *(transport if circuit else []),
        )
        async with start(binary, caller) as peer:
            grant = ("-path", "/history", "-peer", peer)
            await pair(binary, owner, "allow", *grant, "-ttl", "3m")
            waiting = await send(json.dumps({"action": "shuffle", "history": history}))
            assert waiting["status"]["state"] == "input-required", waiting
            result = json.loads(waiting["artifacts"][0]["parts"][0]["text"])
            assert sorted(item["guess"] for item in result) == [2, 3, 9]
        reopened = await stack.enter_async_context(start(binary, caller))
        assert reopened == peer
        key = {"id": waiting["id"]}
        assert (await invoke("tasks/get", key))["status"]["state"] == "input-required"
        await pair(binary, owner, "revoke", *grant)
        await send("well done", waiting, denied=True)
        await pair(binary, owner, "allow", *grant, "-ttl", "3m")
        try:
            assert (await invoke("tasks/get", key))["status"]["state"] == "input-required"
            completed = await send("well done", waiting)
            retrieved = await invoke("tasks/get", key)
            for task in (completed, retrieved):
                assert task["id"] == waiting["id"] and task["contextId"] == waiting["contextId"]
                assert task["status"]["state"] == "completed", task
        finally:
            await pair(binary, owner, "revoke", *grant)
        await invoke("tasks/get", key, denied=True)
        paths = [
            e["addr"]
            for line in (caller / "logs").read_text().splitlines()
            if (e := json.loads(line)).get("msg") == "peer connected" and e["peer"] == identity
        ]
        assert paths and all(("/p2p-circuit" in p) == via_relay for p in paths)
    assert log.read_text().count("Received well done") == 1
    return {
        "relay": via_relay,
        "task": waiting["id"],
        "blockedAnswer": 403,
        "afterRestart": "input-required",
        "afterRegrant": "completed",
        "answers": 1,
    }


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("python", type=Path)
    parser.add_argument("carol", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions must be enabled")
    command = [args.python.absolute(), "-B", "-u", args.carol.resolve()]
    for route in (False, True):
        with TemporaryDirectory(dir="/tmp", prefix="aa-multi-") as tmp:
            async with asyncio.timeout(90):
                result = await exercise(args.bundle.resolve(), command, Path(tmp), route)
                print(json.dumps(result), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
