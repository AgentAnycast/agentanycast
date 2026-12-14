"""Exhaust a real relay circuit after the business action and resolve via read-only A2A."""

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
from ambiguous_submission import RecordedDiagnosis, read_until_recovered, request
from private_http import daemon, export, import_route, relay, serve, unused_port
from standard_protocols import EVIDENCE, diagnosis_app, diagnosis_card
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response


class OversizeReceipt(BaseHTTPMiddleware):
    async def dispatch(self, req, call_next):
        data = await req.json()
        response = await call_next(req)
        if data.get("method") != "SendMessage" or not data["params"]["message"].get("taskId"):
            return response
        body = b"".join([piece async for piece in response.body_iterator])
        assert response.status_code == 200 and b"TASK_STATE_COMPLETED" in body
        # Valid trailing JSON whitespace grows only the acknowledgement. A
        # subsequent GetTask can fit on a fresh circuit without changing state.
        return Response(body + b" " * 150_000, media_type="application/json")


async def main(node, binary):
    with TemporaryDirectory(dir="/tmp", prefix="aa-limit-") as folder, socket.socket() as sock:
        home = Path(folder)
        sock.bind(("127.0.0.1", 0))
        port = unused_port()
        card = diagnosis_card(f"http://127.0.0.1:{port}/a2a", "JSONRPC")
        executor = RecordedDiagnosis()
        app = OversizeReceipt(diagnosis_app(card, "/rpc", executor=executor))
        async with AsyncExitStack() as stack, asyncio.timeout(45):
            upstream = await stack.enter_async_context(serve(app, sock))
            circuit = await stack.enter_async_context(relay(binary, home))
            async with daemon(node, home / "caller", direct=False) as (caller, _):
                pass
            owner, _ = await stack.enter_async_context(
                daemon(
                    node,
                    home / "owner",
                    export("/a2a", upstream + "/rpc", caller),
                    direct=False,
                    relay_enabled=True,
                    relay_address=circuit,
                )
            )
            peer = f"{circuit}/p2p-circuit/p2p/{owner}"
            await stack.enter_async_context(
                daemon(
                    node,
                    home / "caller",
                    import_route("/a2a", port, peer),
                    direct=False,
                    relay_enabled=True,
                )
            )
            scope = {"service_id": owner + "/a2a", "subject_id": "client-a"}
            journal = home / "calls.sqlite"
            auth = {"Authorization": "Bearer test-client-a"}
            async with httpx.AsyncClient(headers=auth, trust_env=False, timeout=12) as http:
                client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(
                    card
                )
                calls = A2ACallJournal(journal, client, **scope)
                initial = request("Run the diagnostic.", str(uuid4()))
                waiting = (await calls.submit(initial)).task
                assert waiting.status.state == pb.TASK_STATE_INPUT_REQUIRED
                answer = request("isolated runner", waiting.context_id, waiting.id)
                lost = await calls.submit(answer)
                assert lost.invocation.acknowledgement == "unknown"
            async with httpx.AsyncClient(headers=auth, trust_env=False, timeout=12) as http:
                client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(
                    card
                )
                restored = A2ACallJournal(journal, client, **scope)
                done = await read_until_recovered(restored, answer.message.message_id)
                assert done.id == waiting.id and done.status.state == pb.TASK_STATE_COMPLETED
                assert done.artifacts[0].parts[0].text == EVIDENCE
            assert executor.executions == [
                (initial.message.message_id, waiting.id),
                (answer.message.message_id, waiting.id),
            ]
            paths = [
                event["addr"]
                for line in (home / "caller/logs").read_text().splitlines()
                if (event := json.loads(line)).get("msg") == "peer connected"
                and event["peer"] == owner
            ]
            assert len(paths) >= 2 and all("/p2p-circuit" in item for item in paths)
            print(json.dumps({"task": done.id, "circuits": len(paths), "answers": 1}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("relay", type=Path)
    args = parser.parse_args()
    asyncio.run(main(args.node, args.relay))
