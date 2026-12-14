"""Use the installed task CLI against unmodified A2A project examples on port 9999."""

import argparse
import asyncio
import json
import os
import socket
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from pair_upgrade import prepare, start
from pairing import pair
from private_http import relay, unused_port

UPSTREAM = "http://127.0.0.1:9999/"


@asynccontextmanager
async def server(command, log, port=9999, name="Hello World Agent"):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
    with log.open("w") as output:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=output,
            stderr=output,
            cwd=log.parent,
            env={"PATH": os.environ["PATH"], "HOME": str(log.parent)},
        )
        try:
            async with asyncio.timeout(25), httpx.AsyncClient(trust_env=False) as http:
                while True:
                    if proc.returncode is not None:
                        raise RuntimeError(log.read_text()[-1000:])
                    try:
                        card = await http.get(
                            f"http://127.0.0.1:{port}/.well-known/agent-card.json"
                        )
                    except httpx.ConnectError:
                        await asyncio.sleep(0.05)
                        continue
                    assert card.status_code == 200 and card.json()["name"] == name
                    break
            yield
        finally:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()


async def probe(bundle, language, command, via_relay, home, paired=None):
    node = bundle / "bin/agentanycastd"
    owner, caller = home / "owner", home / "caller"
    port = unused_port()
    origin = f"http://127.0.0.1:{port}"
    message = str(uuid4())
    text = "check " + message
    expected = f"Hello, World! I have received your request ({text})"
    first = home / "old.log"
    second = home / "new.log"
    async with AsyncExitStack() as stack:
        circuit = await stack.enter_async_context(
            relay(bundle / "bin/agentanycast-relay" if via_relay else None, home)
        )
        listen = f"/ip4/127.0.0.1/tcp/{unused_port()}"
        transport = ["--relay", circuit] if circuit else ["--listen", listen]
        await prepare(bundle, "owner", owner, "--path", "/a2a", "--upstream", UPSTREAM, *transport)
        identity = await stack.enter_async_context(start(node, owner, reserve=via_relay))
        await prepare(
            bundle,
            "caller",
            caller,
            "--path",
            "/a2a",
            "--port",
            port,
            "--owner",
            identity if circuit else listen + "/p2p/" + identity,
            *(transport if circuit else []),
        )

        async def call(action, fail=False, request_id=message, prompt=text):
            env = {
                "AGENTANYCAST_A2A_URL": origin + "/a2a",
                "AGENTANYCAST_A2A_SERVICE": identity + "/a2a",
                "AGENTANYCAST_A2A_SUBJECT": "service",
                "AGENTANYCAST_A2A_TENANT": "",
                "AGENTANYCAST_A2A_TOKEN": "fixture",
                "AGENTANYCAST_A2A_JOURNAL": str(home / "calls.sqlite"),
            }
            if paired:
                from mcp import StdioServerParameters
                from mcp.client import Client

                args = ["-I", "-B", str(paired)]
                params = {"message_id": request_id}
                if action == "submit":
                    args.extend(["--allow", "submit"])
                    params["text"] = prompt
                transport = StdioServerParameters(command=sys.executable, args=args, env=env)
                async with Client(transport, cache=None, read_timeout_seconds=100) as client:
                    result = await client.call_tool("a2a_" + action, params)
                    assert result.is_error == fail, result
                    return json.loads(result.content[0].text)
            args = ["--text", prompt] if action == "submit" else []
            proc = await asyncio.create_subprocess_exec(
                str(Path(sys.executable).with_name("agentanycast")),
                "task",
                action,
                request_id,
                *args,
                env={**os.environ, **env},
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, err = await proc.communicate()
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            assert proc.returncode == int(fail), (out, err)
            return json.loads(out)

        async with server(command, first):
            async with start(node, caller) as peer:
                grant = ("-peer", peer, "-path", "/a2a")
                async with httpx.AsyncClient(trust_env=False) as http:
                    assert (await http.post(origin + "/a2a")).status_code == 403
                    await pair(node, owner, "allow", *grant, "-ttl", "3m")
                    assert (
                        await http.get(origin + "/.well-known/agent-card.json")
                    ).status_code == 404
                task = (await call("submit"))["task"]
                assert task["status"]["state"] == "TASK_STATE_COMPLETED", task
                source = task["status"]["message"] if language == "go" else task["artifacts"][0]
                assert source["parts"][0]["text"] == expected, task
            reopened = await stack.enter_async_context(start(node, caller))
            assert reopened == peer
            retrieved = (await call("show"))["task"]
            assert (retrieved["id"], retrieved["contextId"]) == (task["id"], task["contextId"])
            source = (
                retrieved["status"]["message"] if language == "go" else retrieved["artifacts"][0]
            )
            assert source["parts"][0]["text"] == expected
            await pair(node, owner, "revoke", *grant)
            assert (await call("show", fail=True))["httpStatus"] == 403
        assert first.read_text().count(expected) == 1
        async with server(command, second):
            await pair(node, owner, "allow", *grant, "-ttl", "3m")
            try:
                # Prove the route still works and the owner actually lost the old record.
                control = await call("submit", request_id=str(uuid4()), prompt="new process")
                assert control["task"]["id"] != task["id"]
                assert control["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
                async with httpx.AsyncClient(trust_env=False) as http:
                    answer = await http.post(
                        origin + "/a2a",
                        headers={"A2A-Version": "1.0", "Authorization": "Bearer fixture"},
                        json={
                            "jsonrpc": "2.0",
                            "method": "GetTask",
                            "id": 1,
                            "params": {"id": task["id"]},
                        },
                    )
                    assert answer.json()["error"]["code"] == -32001, answer.text
                for action in ("show", "submit"):
                    unavailable = await call(action, fail=True)
                    assert "error" in unavailable and "task" not in unavailable, unavailable
            finally:
                await pair(node, owner, "revoke", *grant)
        assert expected not in second.read_text()
        assert second.read_text().count("I have received your request (new process)") == 1
        paths = [
            e["addr"]
            for line in (caller / "logs").read_text().splitlines()
            if (e := json.loads(line)).get("msg") == "peer connected" and e["peer"] == identity
        ]
        assert paths and all(("/p2p-circuit" in address) == via_relay for address in paths)
        return {
            "language": language,
            "client": "mcp" if paired else "cli",
            "task": task["id"],
            "relay": via_relay,
            "callerRestart": "recovered",
            "revoked": 403,
            "serverRestart": "unavailable",
            "originalExecutions": 1,
            "freshControl": True,
            "missingTask": -32001,
        }


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("go_binary", type=Path)
    parser.add_argument("python", type=Path)
    parser.add_argument("sample", type=Path)
    parser.add_argument(
        "--paired-tools", type=Path, help="Use the extracted paired.py stdio server"
    )
    args = parser.parse_args()
    if not __debug__ or os.getenv("PYTHONPATH"):
        parser.error("Enable assertions and unset PYTHONPATH")
    for name, command in [
        ("go", [args.go_binary.resolve()]),
        ("python", [args.python.absolute(), "-B", "-u", args.sample.resolve()]),
    ]:
        for via_relay in (False, True):
            with TemporaryDirectory(dir="/tmp", prefix="aa-peer-") as tmp:
                async with asyncio.timeout(140):
                    result = await probe(
                        args.bundle.resolve(),
                        name,
                        command,
                        via_relay,
                        Path(tmp),
                        args.paired_tools,
                    )
                print(json.dumps(result), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
