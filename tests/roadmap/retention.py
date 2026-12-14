"""Expire a result mid-transfer, then remove the owner task before receipts expire."""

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
from a2a.client import ClientConfig, ClientFactory
from a2a.plugins import sequential
from a2a.server.tasks import DatabaseTaskStore
from a2a.types import a2a_pb2 as pb
from a2a.utils.errors import TaskNotFoundError
from agentanycast.a2a_receipts import A2ASubmissionReceipts, AuthorizedIntent
from agentanycast.a2a_recovery import A2ACallJournal
from agentanycast.artifacts import ArtifactDownloadError, download_artifact
from ambiguous_submission import request
from private_http import daemon, export, import_route, relay, serve, unused_port
from sqlalchemy.ext.asyncio import create_async_engine
from standard_protocols import Diagnosis, diagnosis_app, diagnosis_card
from starlette.responses import FileResponse, Response
from starlette.routing import Route
from submission_receipts import expect_error


async def exercise(node, home, circuit, stack):
    port = unused_port()
    origin = f"http://127.0.0.1:{port}"
    card = diagnosis_card(origin + "/a2a", "JSONRPC")
    engine = create_async_engine(f"sqlite+aiosqlite:///{home / 'tasks.sqlite'}")
    stack.push_async_callback(engine.dispose)
    tasks = DatabaseTaskStore(engine)
    await tasks.initialize()
    contexts = {}
    operations = []
    reads = []
    result = home / "owner-result"
    payload = hashlib.shake_256(b"result retained for one range").digest(8192)
    digest = hashlib.sha256(payload).hexdigest()
    result.write_bytes(payload)

    class Owner(Diagnosis):
        async def execute(self, context, queue):
            operations.append(context.message.message_id)
            await super().execute(context, queue)

    async def authorize(params, context):
        contexts[context.user.user_name] = context
        return AuthorizedIntent(context.user.user_name, "", "diagnose", "v1", {})

    async def lookup(query, context):
        return await tasks.get(query.id, context)

    receipts = A2ASubmissionReceipts(
        home / "receipts.sqlite",
        service_id="owner",
        authorize=authorize,
        get_task=lookup,
        retry_window_seconds=300,
    )

    async def artifact(req):
        if req.user.display_name != "client-a":
            return Response(status_code=403)
        reads.append(req.headers.get("range"))
        if len(reads) == 2:
            result.unlink()
        if not result.exists():
            return Response(status_code=410)
        # The service's retention boundary occurs immediately after the first
        # successful range. The next GET must not transparently restart the job.
        return FileResponse(result)

    app = diagnosis_app(
        card,
        "/a2a",
        task_store=tasks,
        plugins=sequential(receipts),
        executor=Owner([pb.Part(url=origin + "/result")], {"size": len(payload), "sha256": digest}),
        extra_routes=[Route("/result", artifact)],
    )
    listener = stack.enter_context(socket.socket())
    listener.bind(("127.0.0.1", 0))
    upstream = await stack.enter_async_context(serve(app, listener))
    async with daemon(node, home / "caller", direct=False) as (caller, _):
        pass
    paths = ("/a2a", "/result")
    routes = "".join(export(path, upstream + path, caller) for path in paths)
    owner, direct = await stack.enter_async_context(
        daemon(
            node,
            home / "owner",
            routes,
            direct=not circuit,
            relay_address=circuit,
            relay_enabled=bool(circuit),
        )
    )
    peer = f"{circuit}/p2p-circuit/p2p/{owner}" if circuit else direct
    imports = "".join(import_route(path, port, peer) for path in paths)
    await stack.enter_async_context(
        daemon(node, home / "caller", imports, direct=False, relay_enabled=bool(circuit))
    )
    http = await stack.enter_async_context(
        httpx.AsyncClient(
            base_url=origin,
            headers={"Authorization": "Bearer test-client-a"},
            trust_env=False,
        )
    )
    client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
    scope = {"service_id": owner + "/a2a", "subject_id": "client-a"}
    calls = A2ACallJournal(home / "journal", client, **scope)
    original = request("Run the diagnostic.", str(uuid4()))
    waiting = (await calls.submit(original)).task
    answer = request("isolated runner", waiting.context_id, waiting.id)
    done = (await calls.submit(answer)).task
    assert done.id == waiting.id and done.status.state == pb.TASK_STATE_COMPLETED
    artifact = done.artifacts[0]
    target = home / "download"
    target.write_bytes(b"previous verified result")
    try:
        await download_artifact(
            http,
            artifact.parts[0].url,
            target,
            size=int(artifact.metadata["size"]),
            sha256=artifact.metadata["sha256"],
            chunk_size=4096,
        )
    except ArtifactDownloadError as exc:
        assert "410" in str(exc), exc
    else:
        raise AssertionError("expired result was published")
    assert reads == ["bytes=0-4095", "bytes=4096-8191"], reads
    assert not result.exists() and not list(home.glob("*.part"))
    assert target.read_bytes() == b"previous verified result"
    assert (
        await http.get("/result", headers={"Authorization": "Bearer test-client-b"})
    ).status_code == 403
    query = pb.GetTaskRequest(id=done.id)
    assert (await client.get_task(query)).status.state == pb.TASK_STATE_COMPLETED
    await tasks.delete(done.id, contexts["client-a"])
    assert await tasks.get(done.id, contexts["client-a"]) is None
    reopened = A2ACallJournal(home / "journal", client, **scope)
    for message in (original, answer):
        recovered = await reopened.recover(message.message.message_id)
        assert recovered.task is None and recovered.invocation.task_id == done.id
        assert (await reopened.submit(message)).task is None
        await expect_error(TaskNotFoundError, client, message)
    assert operations == [original.message.message_id, answer.message.message_id]
    print(
        json.dumps(
            {
                "path": "relay" if circuit else "direct",
                "task": done.id,
                "expiredResult": 410,
                "deletedTask": True,
                "redispatches": 0,
            }
        )
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("--relay", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(dir="/tmp", prefix="aa-expire-") as folder:
        home = Path(folder)
        async with AsyncExitStack() as stack, asyncio.timeout(60):
            circuit = await stack.enter_async_context(relay(args.relay, home))
            await exercise(args.node, home, circuit, stack)


if __name__ == "__main__":
    asyncio.run(main())
