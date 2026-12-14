"""Verify identical resource URIs through two distinct MCP service owners."""

import argparse
import asyncio
from contextlib import AsyncExitStack
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory

import httpx

from private_http import daemon, export, import_route, serve, unused_port
from standard_protocols import RESOURCE, check_mcp, mcp_service


async def probe(binary, home):
    async with daemon(binary, home / "caller") as (caller_id, _):
        pass
    async with AsyncExitStack() as stack:
        listeners = [stack.enter_context(socket.socket()) for _ in range(2)]
        values = ["first owner's evidence", "second owner's evidence"]
        services = []
        for listener, value in zip(listeners, values):
            listener.bind(("127.0.0.1", 0))
            services.append(await stack.enter_async_context(serve(
                mcp_service(value).streamable_http_app(stateless_http=True), listener
            )))
        ports = [unused_port(), unused_port()]
        async with AsyncExitStack() as first:
            first_id, first_address = await first.enter_async_context(
                daemon(binary, home / "a", export("/mcp", services[0] + "/mcp", caller_id),
                       direct_port=ports[0])
            )
            second_id, second_address = await stack.enter_async_context(
                daemon(binary, home / "b", export("/mcp", services[1] + "/mcp", caller_id),
                       direct_port=ports[1])
            )
            assert first_id != second_id
            local_a, local_b = unused_port(), unused_port()
            imports = import_route("/mcp", local_a, first_address) + import_route(
                "/mcp", local_b, second_address
            )
            endpoints = [f"http://127.0.0.1:{local_a}/mcp", f"http://127.0.0.1:{local_b}/mcp"]
            await stack.enter_async_context(daemon(binary, home / "caller", imports))
            for endpoint, value in zip(endpoints, values):
                await check_mcp(endpoint, value)

        # Same owner identity and network address, with the caller removed
        # from that route. The other service grant stays in force.
        async with asyncio.timeout(5):
            while not any(
                entry.get("msg") == "peer disconnected" and entry.get("peer") == first_id
                for line in (home / "caller" / "logs").read_text().splitlines()
                if (entry := json.loads(line))
            ):
                await asyncio.sleep(0.02)
        async with daemon(
            binary, home / "a", export("/mcp", services[0] + "/mcp", second_id),
            direct_port=ports[0],
        ) as (restarted_id, restarted_address):
            assert restarted_id == first_id and restarted_address == first_address
            async with httpx.AsyncClient(timeout=12, trust_env=False) as http:
                read = await http.post(endpoints[0], json={
                    "jsonrpc": "2.0", "id": "read-revoked", "method": "resources/read",
                    "params": {"uri": RESOURCE},
                })
                assert read.status_code == 403 and values[0] not in read.text, read
            await check_mcp(endpoints[1], values[1])

        return {"uri": RESOURCE, "distinctOwners": 2, "crossRead": "none", "revokedRead": 403}


async def main(binary):
    with TemporaryDirectory(prefix="aa-mcp-", dir="/tmp") as tmp:
        async with asyncio.timeout(40):
            print(json.dumps(await probe(binary, Path(tmp))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("daemon", type=Path)
    asyncio.run(main(parser.parse_args().daemon.resolve()))
