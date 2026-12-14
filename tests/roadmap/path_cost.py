"""Measure identical end-to-end workflows over upstream, direct and relay paths."""

import argparse
import asyncio
import json
import logging
import math
import socket
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import a2a_pb2 as pb
from private_http import daemon, export, import_route, relay, serve, unused_port
from standard_protocols import (
    EVIDENCE,
    check_mcp,
    diagnosis_app,
    diagnosis_card,
    get_waiting_task,
    mcp_service,
    send,
)


async def measure(operation, count):
    samples = []
    for _ in range(count):
        start = perf_counter_ns()
        await operation()
        samples.append((perf_counter_ns() - start) / 1_000_000)
    ordered = sorted(samples)
    return {
        "completed": count,
        "firstMs": round(samples[0], 2),
        "p50Ms": round(ordered[math.ceil(count * 0.50) - 1], 2),
        "p95Ms": round(ordered[math.ceil(count * 0.95) - 1], 2),
        "totalMs": round(sum(samples), 2),
    }


async def workflows(a2a_url, mcp_url, count):
    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer test-client-a"}, trust_env=False, timeout=10
    ) as http:
        client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(
            diagnosis_card(a2a_url, "JSONRPC")
        )
        seen = set()

        async def run_task():
            waiting = await get_waiting_task(client)
            assert waiting.id and waiting.id not in seen
            seen.add(waiting.id)
            done = await send(client, "isolated runner", waiting)
            assert done.id == waiting.id and done.context_id == waiting.context_id
            assert done.status.state == pb.TASK_STATE_COMPLETED
            result = await client.get_task(pb.GetTaskRequest(id=waiting.id))
            assert result.id == done.id and result.artifacts[0].parts[0].text == EVIDENCE

        return {
            "a2a": await measure(run_task, count),
            "mcp": await measure(lambda: check_mcp(mcp_url), count),
        }


async def probe(node, home, circuit, count, path, run=workflows):
    with socket.socket() as a, socket.socket() as m:
        a.bind(("127.0.0.1", 0))
        m.bind(("127.0.0.1", 0))
        card = diagnosis_card(f"http://127.0.0.1:{a.getsockname()[1]}/rpc", "JSONRPC")
        app = diagnosis_app(card, "/rpc")
        tools = mcp_service().streamable_http_app(streamable_http_path="/api", stateless_http=True)
        async with serve(app, a) as a_url, serve(tools, m) as m_url:
            if path == "upstream":
                return await run(a_url + "/rpc", m_url + "/api", count)
            async with daemon(node, home / "caller", direct=False) as (caller, _):
                pass
            routes = export("/a2a", a_url + "/rpc", caller) + export("/mcp", m_url + "/api", caller)
            async with daemon(
                node,
                home / "owner",
                routes,
                direct=not circuit,
                relay_address=circuit,
                relay_enabled=bool(circuit),
            ) as (owner, direct):
                peer = f"{circuit}/p2p-circuit/p2p/{owner}" if circuit else direct
                first, second = unused_port(), unused_port()
                assert first != second
                imports = import_route("/a2a", first, peer) + import_route("/mcp", second, peer)
                async with daemon(
                    node, home / "caller", imports, direct=False, relay_enabled=bool(circuit)
                ) as (identity, _):
                    assert identity == caller
                    results = await run(
                        f"http://127.0.0.1:{first}/a2a", f"http://127.0.0.1:{second}/mcp", count
                    )
                connections = [
                    entry["addr"]
                    for line in (home / "caller/logs").read_text().splitlines()
                    if (entry := json.loads(line)).get("msg") == "peer connected"
                    and entry["peer"] == owner
                ]
                assert connections and all(
                    ("/p2p-circuit" in address) == bool(circuit) for address in connections
                )
                return {**results, "ownerConnections": len(connections)}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("relay", type=Path)
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--circuit-bytes", type=int, default=4194304)
    args = parser.parse_args()
    if args.count < 1 or not __debug__:
        parser.error("Require a positive count and enabled assertions")
    logging.disable(logging.INFO)
    for path in ("upstream", "direct", "relay"):
        with TemporaryDirectory(dir="/tmp", prefix="aa-cost-") as folder:
            home = Path(folder)
            async with relay(
                args.relay if path == "relay" else None, home, circuit_bytes=args.circuit_bytes
            ) as circuit:
                result = await probe(args.node, home, circuit, args.count, path)
                if circuit:
                    reservations = [
                        event["byte_limit"]
                        for line in (home / "owner/logs").read_text().splitlines()
                        if (event := json.loads(line)).get("msg") == "relay reserved"
                    ]
                    assert reservations and set(reservations) == {args.circuit_bytes}
                    result["circuitBytes"] = args.circuit_bytes
                print(json.dumps({"path": path, **result}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
