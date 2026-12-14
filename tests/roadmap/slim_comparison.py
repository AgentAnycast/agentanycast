"""Run the shared A2A diagnosis through a local SLIM node."""

import argparse
import asyncio
from importlib.metadata import version
import json
import os
from pathlib import Path
from secrets import token_hex
import sys

from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
import slim_bindings
from slima2a import setup_slim_client
from slima2a.client_transport import ClientConfig, MultiAgentClientFactory, slimrpc_channel_factory
from slima2a.handler import SRPCHandler
from slima2a.types.v1.a2a_pb2_slimrpc import add_A2AServiceServicer_to_server

from standard_protocols import Diagnosis, diagnosis_card, finish_diagnosis, get_waiting_task


def card():
    return diagnosis_card("agentanycast/m0/diagnosis", "slimrpc")


async def serve(endpoint, secret):
    _, app, name, connection = await setup_slim_client(
        "agentanycast", "m0", "diagnosis", slim_url=endpoint, secret=secret, log_level="warn"
    )
    agent_card = card()
    handler = DefaultRequestHandler(Diagnosis(), InMemoryTaskStore(), agent_card)
    server = slim_bindings.Server.new_with_connection(app, name, connection)
    add_A2AServiceServicer_to_server(SRPCHandler(agent_card, handler), server)
    print("READY", flush=True)
    await server.serve_async()


async def probe(endpoint):
    secret = token_hex(32)
    # Each endpoint uses a distinct process because the Python bindings reuse
    # one SLIM service and reject a second connection to the same node.
    server = await asyncio.create_subprocess_exec(
        sys.executable, str(Path(__file__)), "--endpoint", endpoint, "--serve",
        env={**os.environ, "AGENTANYCAST_M0_SLIM_SECRET": secret},
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        while (line := await server.stdout.readline()).strip() != b"READY":
            if not line:
                raise RuntimeError("diagnosis service exited before registering")
        _, caller, _, connection = await setup_slim_client(
            "agentanycast", "m0", "caller", slim_url=endpoint, secret=secret, log_level="warn"
        )
        config = ClientConfig(
            supported_protocol_bindings=["slimrpc"],
            streaming=False,
            slimrpc_channel_factory=slimrpc_channel_factory(caller, connection),
        )
        async with MultiAgentClientFactory(config).create(card()) as client:
            waiting = await get_waiting_task(client)
            await finish_diagnosis(client, waiting)
        print(json.dumps({
            "binding": "SLIMRPC",
            "a2aSdk": version("a2a-sdk"),
            "slimA2a": version("slima2a"),
            "bindings": version("slim-bindings"),
            "continuedTask": waiting.id,
            "decline": "rejected",
            "artifact": "verified",
        }))
    finally:
        if server.returncode is None:
            server.terminate()
            try:
                await asyncio.wait_for(server.wait(), 3)
            except TimeoutError:
                server.kill()
                await server.wait()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default="http://127.0.0.1:46357")
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve:
        await serve(args.endpoint, os.environ["AGENTANYCAST_M0_SLIM_SECRET"])
    else:
        async with asyncio.timeout(15):
            await probe(args.endpoint)


if __name__ == "__main__":
    asyncio.run(main())
