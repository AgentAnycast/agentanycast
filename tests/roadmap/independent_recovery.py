"""Recover an A2A release-check task through an independent HTTP profile owner."""

import argparse
import asyncio
import hashlib
import json
import socket
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from a2a.helpers.proto_helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from a2a.server.routes.jsonrpc_routes import create_jsonrpc_routes
from a2a.server.tasks import DatabaseTaskStore, TaskUpdater
from a2a.types import a2a_pb2 as pb
from private_http import daemon, export, import_route, relay, serve, unused_port
from profile_interop import invoke, serve_peer
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.applications import Starlette
from starlette.authentication import (
    AuthCredentials,
    AuthenticationBackend,
    AuthenticationError,
    SimpleUser,
)
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.responses import Response


class Accounts(AuthenticationBackend):
    async def authenticate(self, conn):
        principals = {
            "Bearer caller": "first",
            "Bearer refreshed": "first",
            "Bearer foreign": "second",
        }
        subject = principals.get(conn.headers.get("authorization"))
        if subject:
            return AuthCredentials(["authenticated"]), SimpleUser(subject)
        raise AuthenticationError("Caller credentials required")


class Inventory(AgentExecutor):
    """Only standard A2A operations. Owner chooses the file and allowed action."""

    def __init__(self, file, calls):
        self.file = file
        self.calls = calls

    async def execute(self, context, queue):
        self.calls.append(context.message.message_id)
        updater = TaskUpdater(queue, context.task_id, context.context_id)
        if context.current_task is None:
            await queue.enqueue_event(new_task_from_user_message(context.message))
            await updater.requires_input(
                pb.Message(
                    message_id=str(uuid4()),
                    role=pb.ROLE_AGENT,
                    parts=[pb.Part(text="Return manifest digest?")],
                )
            )
        elif context.get_user_input() == "yes":
            result = hashlib.sha256(self.file.read_bytes()).hexdigest()
            await updater.add_artifact([pb.Part(text=result)], name="manifest")
            await updater.complete()
        else:
            await updater.reject()

    async def cancel(self, context, queue):
        await TaskUpdater(queue, context.task_id, context.context_id).cancel()


async def upstream(stack, bundle, home, calls):
    sock = stack.enter_context(socket.socket())
    sock.bind(("127.0.0.1", 0))
    engine = create_async_engine(f"sqlite+aiosqlite:///{home / 'owner.db'}")
    stack.push_async_callback(engine.dispose)
    store = DatabaseTaskStore(engine)
    await store.initialize()
    handler = DefaultRequestHandlerV2(
        Inventory(bundle / "SHA256SUMS", calls),
        store,
        pb.AgentCard(
            name="inventory",
            version="1",
            description="Check a release digest",
            default_input_modes=["text/plain"],
            default_output_modes=["text/plain"],
            capabilities=pb.AgentCapabilities(),
            skills=[
                pb.AgentSkill(
                    id="manifest",
                    name="Manifest",
                    description="Retrieve the staged inventory digest",
                    tags=["release"],
                )
            ],
            supported_interfaces=[
                pb.AgentInterface(
                    url=f"http://127.0.0.1:{sock.getsockname()[1]}/rpc",
                    protocol_binding="JSONRPC",
                    protocol_version="1.0",
                )
            ],
        ),
    )
    stack.push_async_callback(handler.aclose)
    app = Starlette(
        routes=create_jsonrpc_routes(handler, "/rpc"),
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=Accounts(),
                on_error=lambda conn, exc: Response(status_code=401),
            )
        ],
    )
    return await stack.enter_async_context(serve(app, sock)) + "/rpc"


def message(text, context, task=None):
    body = {
        "role": "ROLE_USER",
        "messageId": str(uuid4()),
        "contextId": context,
        "parts": [{"text": text}],
    }
    if task:
        body["taskId"] = task
    return {"message": body}


async def probe(bundle, home, via_relay, independent_owner, peer):
    node = bundle / "bin/agentanycastd"
    key = home / "independent.key"
    reference = await invoke(peer, "key", key)
    calls = []
    context = str(uuid4())
    initial = message("Verify the release", context)
    task = None
    async with AsyncExitStack() as stack:
        address = await stack.enter_async_context(
            relay(bundle / "bin/agentanycast-relay" if via_relay else None, home)
        )
        async with daemon(node, home / "node", direct=False) as (identity, _):
            pass
        for phase in ("submit", "resume", "retrieve"):
            # Reopen the authoritative database and both transport endpoints
            # for each operation. Keep only task/context IDs and local keys.
            async with AsyncExitStack() as run:
                http = port = None
                service = await upstream(run, bundle, home, calls)
                if independent_owner:
                    remote = await run.enter_async_context(
                        serve_peer(peer, home, key, identity, service, address)
                    )
                    assert remote.endswith("/p2p/" + reference)
                    port = unused_port()
                    observed, _ = await run.enter_async_context(
                        daemon(
                            node,
                            home / "node",
                            import_route("/handoff", port, remote),
                            direct=False,
                            relay_enabled=via_relay,
                        )
                    )
                    http = await run.enter_async_context(
                        httpx.AsyncClient(trust_env=False, timeout=12)
                    )
                else:
                    observed, direct = await run.enter_async_context(
                        daemon(
                            node,
                            home / "node",
                            export("/handoff", service, reference),
                            direct=not address,
                            relay_enabled=via_relay,
                            relay_address=address,
                        )
                    )
                    remote = f"{address}/p2p-circuit/p2p/{observed}" if address else direct
                assert observed == identity

                async def rpc(
                    method,
                    params,
                    token="refreshed",
                    denied=False,
                    *,
                    http=http,
                    port=port,
                    remote=remote,
                ):
                    call_id = str(uuid4())
                    request = {"jsonrpc": "2.0", "id": call_id, "method": method, "params": params}
                    if independent_owner:
                        response = await http.post(
                            f"http://127.0.0.1:{port}/handoff",
                            json=request,
                            headers={"Authorization": "Bearer " + token, "A2A-Version": "1.0"},
                        )
                        response.raise_for_status()
                        body = response.json()
                    else:
                        output = json.loads(
                            await invoke(
                                peer,
                                "a2a",
                                key,
                                remote,
                                "POST",
                                "/handoff",
                                token,
                                data=json.dumps(request).encode(),
                            )
                        )
                        assert ("/p2p-circuit" in output["connection"]) == via_relay
                        assert output["status"] == 200, output
                        body = json.loads(output["body"])
                    assert body["id"] == call_id
                    if denied:
                        assert body["error"]["code"] == -32001 and "result" not in body, body
                        return
                    assert "result" in body, body
                    return body["result"]

                if phase == "submit":
                    waiting = (await rpc("SendMessage", initial, token="caller"))["task"]
                    assert waiting["contextId"] == context
                    assert waiting["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
                    task = waiting["id"]
                else:
                    await rpc("GetTask", {"id": task}, token="foreign", denied=True)
                    result = await rpc("GetTask", {"id": task})
                    assert result["id"] == task and result["contextId"] == context
                    if phase == "resume":
                        assert (
                            result["status"]["message"]["parts"][0]["text"]
                            == "Return manifest digest?"
                        )
                        answer = message("yes", context, task)
                        done = (await rpc("SendMessage", answer))["task"]
                        assert (
                            done["id"] == task and done["status"]["state"] == "TASK_STATE_COMPLETED"
                        )
                    else:
                        assert result["status"]["state"] == "TASK_STATE_COMPLETED"
                        expected = hashlib.sha256((bundle / "SHA256SUMS").read_bytes()).hexdigest()
                        assert result["artifacts"][0]["parts"][0]["text"] == expected
                if independent_owner:
                    paths = [
                        e["addr"]
                        for line in (home / "node/logs").read_text().splitlines()
                        if (e := json.loads(line)).get("msg") == "peer connected"
                        and e["peer"] == reference
                    ]
                    assert paths and all(("/p2p-circuit" in path) == via_relay for path in paths)
    assert calls == [initial["message"]["messageId"], answer["message"]["messageId"]]
    print(
        json.dumps(
            {
                "task": task,
                "relay": via_relay,
                "independentOwner": independent_owner,
                "executions": len(calls),
                "manifest": expected,
            }
        ),
        flush=True,
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--peer", type=Path)
    args = parser.parse_args()
    for via_relay in (False, True):
        for owner in (True, False):
            with TemporaryDirectory(prefix="aa-interop-", dir="/tmp") as folder:
                async with asyncio.timeout(60):
                    await probe(
                        args.bundle,
                        Path(folder),
                        via_relay,
                        owner,
                        args.peer or args.bundle / "bin/profile_peer",
                    )


if __name__ == "__main__":
    asyncio.run(main())
