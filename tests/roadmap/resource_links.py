"""Distinguish owner-served MCP resources, empty results and unsupported links."""

import argparse
import asyncio
import json
import socket
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import ResourceLink
from private_http import daemon, export, import_route, relay, serve, unused_port
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route


async def probe(bundle, home, via_relay):
    binary = bundle / "bin/agentanycastd"
    direct_reads = []

    async def unrelated(request):
        direct_reads.append(request.url.path)
        return Response("unrelated local file")

    async with AsyncExitStack() as stack:

        async def host(app):
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
            return await stack.enter_async_context(serve(app, listener))

        origin = await host(Starlette(routes=[Route("/{path:path}", unrelated)]))
        urls = [origin + suffix for suffix in ("/report", "/empty", "/unsupported")]
        server = MCPServer("release", version="0.1")

        @server.tool()
        def evidence() -> list[ResourceLink]:
            return [ResourceLink(type="resource_link", uri=url, name=url) for url in urls]

        @server.resource(urls[0])
        def report() -> str:
            return "owner report"

        @server.resource(urls[1])
        def empty() -> str:
            return ""

        upstream = await host(server.streamable_http_app(stateless_http=True))
        circuit = await stack.enter_async_context(
            relay(bundle / "bin/agentanycast-relay" if via_relay else None, home)
        )
        async with daemon(binary, home / "caller", direct=False) as (caller, _):
            pass
        owner, direct = await stack.enter_async_context(
            daemon(
                binary,
                home / "owner",
                export("/mcp", upstream + "/mcp", caller),
                direct=not via_relay,
                relay_enabled=via_relay,
                relay_address=circuit,
            )
        )
        peer = f"{circuit}/p2p-circuit/p2p/{owner}" if via_relay else direct
        port = unused_port()
        await stack.enter_async_context(
            daemon(
                binary,
                home / "caller",
                import_route("/mcp", port, peer),
                direct=False,
                relay_enabled=via_relay,
            )
        )
        async with Client(f"http://127.0.0.1:{port}/mcp", raise_exceptions=True) as client:
            response = await client.call_tool("evidence", {})
            links = [str(item.uri) for item in response.content]
            assert links == urls, response
            report_result = await client.read_resource(links[0])
            empty_result = await client.read_resource(links[1])
            assert report_result.contents[0].text == "owner report"
            assert empty_result.contents[0].text == ""
            try:
                await client.read_resource(links[2])
            except MCPError as exc:
                code = exc.error.code
                assert code in (-32002, -32602), exc
            else:
                raise AssertionError("Owner did not reject an unsupported reference")
            assert not direct_reads
        print(
            json.dumps(
                {
                    "relay": via_relay,
                    "ownerRead": True,
                    "emptyText": True,
                    "unsupported": code,
                    "directReads": len(direct_reads),
                }
            )
        )


async def main(bundle):
    for via_relay in (False, True):
        with TemporaryDirectory(dir="/tmp", prefix="aa-links-") as tmp:
            async with asyncio.timeout(45):
                await probe(bundle, Path(tmp), via_relay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    asyncio.run(main(parser.parse_args().bundle.resolve()))
