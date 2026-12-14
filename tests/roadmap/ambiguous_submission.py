"""Recover lost A2A acknowledgements after the owner daemon stops."""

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
from agentanycast.a2a_recovery import A2ACallJournal
from private_http import daemon, export, import_route, relay, serve, unused_port
from standard_protocols import EVIDENCE, Diagnosis, diagnosis_app, diagnosis_card


class RecordedDiagnosis(Diagnosis):
    def __init__(self):
        super().__init__()
        self.executions = []

    async def execute(self, context, queue):
        self.executions.append((context.message.message_id, context.task_id))
        await super().execute(context, queue)


class HoldReply:
    """Pause after the A2A handler has completed but before sending its response."""

    def __init__(self, application):
        self.application = application
        self.armed = False
        self.reached = asyncio.Event()
        self.release = asyncio.Event()

    def arm(self):
        self.armed = True
        self.reached.clear()
        self.release.clear()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.armed:
            await self.application(scope, receive, send)
            return
        self.armed = False

        async def delayed_send(event):
            if event["type"] == "http.response.start":
                assert event["status"] == 200
                self.reached.set()
                await self.release.wait()
            await send(event)

        await self.application(scope, receive, delayed_send)


def request(text, context_id, task_id=""):
    return pb.SendMessageRequest(
        message=pb.Message(
            message_id=str(uuid4()),
            context_id=context_id,
            task_id=task_id,
            role=pb.ROLE_USER,
            parts=[pb.Part(text=text)],
        )
    )


async def lose_acknowledgement(service, log, outgoing, owner_stack):
    service.arm()
    async with asyncio.TaskGroup() as actions:
        submission = actions.create_task(log.submit(outgoing))
        try:
            async with asyncio.timeout(10):
                await service.reached.wait()
            assert not submission.done()
            await owner_stack.aclose()
        finally:
            service.release.set()
    return submission.result()


async def read_until_recovered(log, message_id):
    async with asyncio.timeout(15):
        while True:
            result = await log.recover(message_id)
            if result.task is not None:
                return result.task
            await asyncio.sleep(0.1)


async def check(node, home, relay_address, upstream, gate, executor, caller_port):
    async with daemon(node, home / "caller", direct=False) as (caller, _):
        pass
    owner_port = unused_port()
    routes = export("/a2a", upstream + "/a2a", caller)

    def serve_owner():
        return daemon(
            node,
            home / "owner",
            routes,
            direct=relay_address is None,
            direct_port=owner_port,
            relay_address=relay_address,
            relay_enabled=bool(relay_address),
        )

    card = diagnosis_card(f"http://127.0.0.1:{caller_port}/a2a", "JSONRPC")
    path = home / "invocations.sqlite"
    auth = {"Authorization": "Bearer test-client-a"}
    initial = request("Run the diagnostic.", str(uuid4()))
    async with AsyncExitStack() as owner_stack, AsyncExitStack() as caller_stack:
        owner, address = await owner_stack.enter_async_context(serve_owner())
        if relay_address:
            address = f"{relay_address}/p2p-circuit/p2p/{owner}"
        recovery_scope = {"service_id": f"{owner}/a2a", "subject_id": "client-a"}
        await caller_stack.enter_async_context(
            daemon(
                node,
                home / "caller",
                import_route("/a2a", caller_port, address),
                direct=False,
                relay_enabled=bool(relay_address),
            )
        )
        async with httpx.AsyncClient(headers=auth, timeout=12, trust_env=False) as http:
            client = ClientFactory(
                ClientConfig(httpx_client=http, streaming=False)
            ).create(card)
            log = A2ACallJournal(path, client, **recovery_scope)
            unknown = await lose_acknowledgement(gate, log, initial, owner_stack)
            assert unknown.invocation.acknowledgement == "unknown"
            assert not unknown.invocation.task_id

        # Recreate the SDK client and journal with rotated credentials. A repeat
        # call with the existing message ID only reads the journal.
        auth = {"Authorization": "Bearer test-client-a-rotated"}
        async with (
            AsyncExitStack() as owner_stack,
            httpx.AsyncClient(
                headers=auth,
                timeout=12,
                trust_env=False,
            ) as http,
        ):
            assert (await owner_stack.enter_async_context(serve_owner()))[0] == owner
            client = ClientFactory(
                ClientConfig(httpx_client=http, streaming=False)
            ).create(card)
            log = A2ACallJournal(path, client, **recovery_scope)
            same = await log.submit(initial)
            assert same.invocation == unknown.invocation
            waiting = await read_until_recovered(log, initial.message.message_id)
            assert waiting.status.state == pb.TASK_STATE_INPUT_REQUIRED
            assert waiting.context_id == initial.message.context_id
            followup = request("isolated runner", waiting.context_id, waiting.id)
            uncertain_answer = await lose_acknowledgement(
                gate, log, followup, owner_stack
            )
            assert uncertain_answer.invocation.acknowledgement == "unknown"
            assert uncertain_answer.invocation.task_id == waiting.id

        async with (
            serve_owner(),
            httpx.AsyncClient(headers=auth, timeout=12, trust_env=False) as http,
        ):
            client = ClientFactory(
                ClientConfig(httpx_client=http, streaming=False)
            ).create(card)
            log = A2ACallJournal(path, client, **recovery_scope)
            assert (
                await log.submit(followup)
            ).invocation == uncertain_answer.invocation
            completed = await read_until_recovered(log, followup.message.message_id)
            assert (
                completed.id == waiting.id
                and completed.context_id == waiting.context_id
            )
            assert completed.status.state == pb.TASK_STATE_COMPLETED
            assert completed.artifacts[0].parts[0].text == EVIDENCE

    assert executor.executions == [
        (initial.message.message_id, waiting.id),
        (followup.message.message_id, waiting.id),
    ]
    return {
        "task": waiting.id,
        "lostAcknowledgements": 2,
        "submissions": 1,
        "answers": 1,
        "connection": "relay" if relay_address else "direct",
    }


async def main(node, relay_binary):
    with (
        TemporaryDirectory(prefix="aa-ack-", dir="/tmp") as tmp,
        socket.socket() as listener,
    ):
        home = Path(tmp)
        listener.bind(("127.0.0.1", 0))
        caller_port = unused_port()
        card = diagnosis_card(f"http://127.0.0.1:{caller_port}/a2a", "JSONRPC")
        executor = RecordedDiagnosis()
        gate = HoldReply(diagnosis_app(card, "/a2a", executor=executor))
        async with (
            asyncio.timeout(75),
            serve(gate, listener) as upstream,
            relay(
                relay_binary,
                home,
            ) as relay_address,
        ):
            print(
                json.dumps(
                    await check(
                        node, home, relay_address, upstream, gate, executor, caller_port
                    )
                )
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("--relay", type=Path)
    args = parser.parse_args()
    asyncio.run(main(args.node.resolve(), args.relay.resolve() if args.relay else None))
