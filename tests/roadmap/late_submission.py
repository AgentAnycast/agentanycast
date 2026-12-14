"""A no-record query while a submission is in transit must not authorize a new owner."""

import argparse
import asyncio
import json
import socket
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import a2a_pb2 as pb
from agentanycast.a2a_recovery import A2ACallJournal, InvocationConflictError
from ambiguous_submission import RecordedDiagnosis, read_until_recovered, request
from private_http import daemon, export, import_route, relay, serve, unused_port
from standard_protocols import diagnosis_app, diagnosis_card
from starlette.middleware.base import BaseHTTPMiddleware


class BeforeDispatch(BaseHTTPMiddleware):
    def __init__(self, app):
        super().__init__(app)
        self.arrived = asyncio.Event()
        self.release = asyncio.Event()
        self.sent = 0

    async def dispatch(self, req, call_next):
        if (await req.json())["method"] == "SendMessage":
            self.sent += 1
            self.arrived.set()
            await self.release.wait()
        return await call_next(req)


async def endpoint(stack, home, node, circuit, caller, label):
    listener = stack.enter_context(socket.socket())
    listener.bind(("127.0.0.1", 0))
    port = unused_port()
    card = diagnosis_card(f"http://127.0.0.1:{port}/a2a", "JSONRPC")
    service = RecordedDiagnosis()
    gate = BeforeDispatch(diagnosis_app(card, "/rpc", executor=service))
    if label == "B":
        gate.release.set()
    origin = await stack.enter_async_context(serve(gate, listener))
    owner, direct = await stack.enter_async_context(
        daemon(
            node,
            home / label,
            export("/a2a", origin + "/rpc", caller),
            direct=not circuit,
            relay_enabled=bool(circuit),
            relay_address=circuit,
        )
    )
    remote = f"{circuit}/p2p-circuit/p2p/{owner}" if circuit else direct
    return card, owner, import_route("/a2a", port, remote), service, gate


async def probe(bundle, home, via_relay):
    node = bundle / "bin/agentanycastd"
    async with AsyncExitStack() as stack:
        circuit = await stack.enter_async_context(
            relay(bundle / "bin/agentanycast-relay" if via_relay else None, home)
        )
        async with daemon(node, home / "caller", direct=False) as (caller, _):
            pass
        a, b = [await endpoint(stack, home, node, circuit, caller, label) for label in ("A", "B")]
        assert a[1] != b[1]
        await stack.enter_async_context(
            daemon(node, home / "caller", a[2] + b[2], direct=False, relay_enabled=via_relay)
        )
        path = home / "calls.sqlite"

        async def connect(target, timeout=15):
            http = await stack.enter_async_context(
                httpx.AsyncClient(
                    headers={"Authorization": "Bearer test-client-a"},
                    trust_env=False,
                    timeout=timeout,
                )
            )
            client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(
                target[0]
            )
            journal = A2ACallJournal(
                path,
                client,
                service_id=target[1] + "/a2a",
                subject_id="client-a",
                allow_idempotent_retry=True,
            )
            return client, journal

        original = request("Run the diagnostic.", str(uuid4()))
        message_id = original.message.message_id
        _, sender = await connect(a, httpx.Timeout(15, read=2))
        attempt = asyncio.create_task(sender.submit(original))
        try:
            await asyncio.wait_for(a[4].arrived.wait(), 10)
            assert (await attempt).invocation.acknowledgement == "unknown"
            first, recovered = await connect(a)
            second, alternate = await connect(b)
            query = pb.ListTasksRequest(context_id=original.message.context_id)
            # Both services are reachable, and A genuinely has no record yet.
            for client in (first, second):
                listing = await client.list_tasks(query)
                assert not listing.tasks and not listing.next_page_token
            unknown = await recovered.recover(message_id)
            assert unknown.task is None and unknown.invocation.acknowledgement == "unknown"
            assert (await recovered.submit(original)).invocation == unknown.invocation
            for call in (alternate.submit, alternate.retry_idempotent):
                try:
                    await call(original)
                except InvocationConflictError:
                    pass
                else:
                    raise AssertionError("the invocation switched owners after an empty query")
            assert not a[3].executions and not b[3].executions
            assert (a[4].sent, b[4].sent) == (1, 0)
        finally:
            a[4].release.set()
            await attempt
        waiting = await read_until_recovered(recovered, message_id)
        assert waiting.context_id == query.context_id
        assert waiting.status.state == pb.TASK_STATE_INPUT_REQUIRED
        assert a[3].executions == [(message_id, waiting.id)]
        assert not b[3].executions and not (await second.list_tasks(query)).tasks
        assert (a[4].sent, b[4].sent) == (1, 0)
        print(
            json.dumps(
                {
                    "path": "relay" if via_relay else "direct",
                    "task": waiting.id,
                    "noRecordBeforeRelease": True,
                    "submissionsA": 1,
                    "submissionsB": 0,
                }
            )
        )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    for via_relay in (False, True):
        with TemporaryDirectory(dir="/tmp", prefix="aa-late-") as folder:
            async with asyncio.timeout(60):
                await probe(args.bundle, Path(folder), via_relay)


if __name__ == "__main__":
    asyncio.run(main())
