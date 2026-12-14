"""Check live, per-route owner grants against real A2A task recovery."""

import argparse
import asyncio
import json
import socket
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import a2a_pb2 as pb
from private_http import daemon, import_route, relay, serve, unused_port
from standard_protocols import EVIDENCE, diagnosis_app, diagnosis_card, get_waiting_task, send


async def pair(binary, directory, action, *args, error=False):
    process = await asyncio.create_subprocess_exec(
        str(binary),
        "pair",
        action,
        "-config",
        str(directory / "node.toml"),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, errors = await process.communicate()
    assert process.returncode == int(error), (output, errors)
    return None if error else json.loads(output)


async def probe(binary, home, circuit):
    port = unused_port()
    endpoint = f"http://127.0.0.1:{port}"
    card = diagnosis_card(endpoint + "/a2a", "JSONRPC")
    owner_dir = home / "owner"
    caller_dir = home / "caller"
    async with AsyncExitStack() as stack:
        listener = stack.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        app = diagnosis_app(card, "/rpc")
        upstream = await stack.enter_async_context(serve(app, listener))
        routes = "".join(
            f'\n[[private_http.exports]]\npath = "{path}"\nupstream = "{upstream}/rpc"\n'
            f'grant_dir = "{home}/grants"\n'
            for path in ("/a2a", "/other")
        )
        async with daemon(binary, caller_dir, direct=False) as (caller, _):
            pass
        assert await pair(binary, caller_dir, "identity") == {"peer": caller}
        owner, address = await stack.enter_async_context(
            daemon(
                binary,
                owner_dir,
                routes,
                direct=not circuit,
                relay_enabled=bool(circuit),
                relay_address=circuit,
            )
        )
        assert await pair(binary, owner_dir, "identity") == {"peer": owner}
        if circuit:
            address = f"{circuit}/p2p-circuit/p2p/{owner}"
        imports = "".join(import_route(path, port, address) for path in ("/a2a", "/other"))
        await stack.enter_async_context(
            daemon(binary, caller_dir, imports, direct=False, relay_enabled=bool(circuit))
        )
        http = await stack.enter_async_context(httpx.AsyncClient(trust_env=False, timeout=12))
        client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)

        async def policy(action, *args, path="/a2a", error=False):
            return await pair(
                binary, owner_dir, action, "-peer", caller, "-path", path, *args, error=error
            )

        async def status(path, expected):
            # Missing application credentials yield 401 only after route admission.
            response = await http.post(endpoint + path)
            assert response.status_code == expected, (response.status_code, response.text)

        await status("/a2a", 403)
        await policy("allow", error=True)
        assert (await policy("status"))["state"] == "absent"
        assert (await policy("allow", "-ttl", "1h"))["state"] == "active"
        await status("/a2a", 401)
        await status("/other", 403)
        http.headers["Authorization"] = "Bearer test-client-a"
        waiting = await get_waiting_task(client)
        assert (await policy("revoke"))["state"] == "absent"
        await status("/a2a", 403)
        del http.headers["Authorization"]
        await policy("allow", "-ttl", "1h", path="/other")
        await policy("allow", "-ttl", "2s")
        await status("/a2a", 401)
        await asyncio.sleep(2.1)
        assert (await policy("status"))["state"] == "expired"
        await status("/a2a", 403)
        await status("/other", 401)
        await policy("allow", "-ttl", "1h")
        http.headers["Authorization"] = "Bearer test-client-a-rotated"
        restored = await client.get_task(pb.GetTaskRequest(id=waiting.id))
        assert restored.id == waiting.id and restored.status.state == pb.TASK_STATE_INPUT_REQUIRED
        result = await send(client, "isolated runner", restored)
        assert result.id == waiting.id and result.status.state == pb.TASK_STATE_COMPLETED
        assert result.artifacts[0].parts[0].text == EVIDENCE
        await policy("revoke")
        await status("/a2a", 403)
        print(
            json.dumps(
                {
                    "path": "relay" if circuit else "direct",
                    "resumed": result.id,
                    "revoked": True,
                    "expired": True,
                }
            )
        )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("--relay", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(dir="/tmp", prefix="aa-grants-") as folder:
        home = Path(folder)
        async with asyncio.timeout(90), relay(args.relay, home) as circuit:
            await probe(args.node, home, circuit)


if __name__ == "__main__":
    asyncio.run(main())
