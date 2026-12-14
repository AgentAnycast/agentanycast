"""Restore a paired A2A service and its artifacts behind a replacement relay."""

import argparse
import asyncio
import hashlib
import json
import os
import shutil
from contextlib import AsyncExitStack, asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import httpx
import uvicorn
from a2a.client import ClientConfig, ClientFactory
from a2a.server.tasks import DatabaseTaskStore
from a2a.types import a2a_pb2 as pb
from a2a.utils.errors import TaskNotFoundError
from agentanycast.artifacts import download_artifact
from private_http import daemon, export, import_route, relay, serve_process, unused_port
from sqlalchemy.ext.asyncio import create_async_engine
from standard_protocols import (
    QUESTION,
    Diagnosis,
    diagnosis_app,
    diagnosis_card,
    get_waiting_task,
    send,
)
from starlette.responses import FileResponse, Response
from starlette.routing import Route

PAYLOAD = hashlib.shake_256(b"persistent A2A diagnostic result").digest(24 * 1024)
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
AUTHORIZED = {"Authorization": "Bearer test-client-a"}


class RecordedDiagnosis(Diagnosis):
    def __init__(self, home, artifact_url):
        super().__init__(
            [pb.Part(url=artifact_url, media_type="application/octet-stream")],
            {"size": len(PAYLOAD), "sha256": DIGEST},
        )
        self.log = home / "calls"

    async def execute(self, context, queue):
        with self.log.open("a") as output:
            print(
                json.dumps(
                    {
                        "task": context.task_id,
                        "resumed": context.current_task is not None,
                    }
                ),
                file=output,
            )
        await super().execute(context, queue)


async def serve(home, port, artifact_origin):
    (home / "sdk.version").write_text(version("a2a-sdk"))
    engine = create_async_engine(f"sqlite+aiosqlite:///{home / 'tasks.sqlite'}")
    store = DatabaseTaskStore(engine)
    diagnosis = RecordedDiagnosis(home, artifact_origin + "/artifact")

    async def artifact(request):
        if request.user.display_name != "client-a":
            return Response(status_code=403)
        return FileResponse(home / "artifact")

    card = diagnosis_card(f"http://127.0.0.1:{port}/a2a", "JSONRPC")
    app = diagnosis_app(
        card,
        "/a2a",
        executor=diagnosis,
        task_store=store,
        extra_routes=[Route("/artifact", artifact)],
    )
    try:
        await store.initialize()
        await uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port)).serve()
    finally:
        await engine.dispose()


@asynccontextmanager
async def collaboration(
    node_binary,
    relay_binary,
    owner_home,
    relay_home,
    caller_home,
    caller_id,
    caller_port,
    artifact_port,
    python=None,
):
    relay_home.mkdir()
    port = unused_port()
    artifact_origin = f"http://127.0.0.1:{artifact_port}"
    upstream = f"http://127.0.0.1:{port}"
    routes = export("/a2a", upstream + "/a2a", caller_id) + export(
        "/artifact", upstream + "/artifact", caller_id
    )
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            # Cold Python imports can exceed 12 seconds on emulated amd64.
            # Allow startup time separately from actual request deadlines.
            serve_process(
                Path(__file__).resolve(),
                owner_home,
                port,
                artifact_origin,
                startup_timeout=40,
                python=python,
            )
        )
        relay_address = await stack.enter_async_context(relay(relay_binary, relay_home))
        owner, _ = await stack.enter_async_context(
            daemon(
                node_binary,
                owner_home / "peer",
                routes,
                relay_address=relay_address,
                direct=False,
                relay_enabled=True,
            )
        )
        target = f"{relay_address}/p2p-circuit/p2p/{owner}"
        imports = import_route("/a2a", caller_port, target) + import_route(
            "/artifact", artifact_port, target
        )
        live_caller, _ = await stack.enter_async_context(
            daemon(node_binary, caller_home, imports, direct=False, relay_enabled=True)
        )
        assert live_caller == caller_id
        yield owner, relay_address, target


def client(http, port):
    card = diagnosis_card(f"http://127.0.0.1:{port}/a2a", "JSONRPC")
    return ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)


async def verify_migrated_result(http, artifact_origin, task, output):
    assert task.status.state == pb.TASK_STATE_COMPLETED
    artifact = task.artifacts[0]
    async with httpx.AsyncClient(
        base_url=artifact_origin, headers=http.headers, timeout=12
    ) as data:
        result = await download_artifact(
            data,
            artifact.parts[0].url,
            output,
            size=int(artifact.metadata["size"]),
            sha256=artifact.metadata["sha256"],
        )
    assert result.read_bytes() == PAYLOAD


async def probe(node_binary, relay_binary, home, original_python=None):
    original = home / "original"
    original.mkdir()
    (original / "artifact").write_bytes(PAYLOAD)
    caller_home = home / "caller"
    caller_port, artifact_port = unused_port(), unused_port()
    artifact_origin = f"http://127.0.0.1:{artifact_port}"

    async with daemon(node_binary, caller_home, direct=False) as (caller_id, _):
        pass
    async with httpx.AsyncClient(headers=AUTHORIZED, timeout=15, trust_env=False) as http:
        a2a = client(http, caller_port)
        async with collaboration(
            node_binary,
            relay_binary,
            original,
            home / "relay-before",
            caller_home,
            caller_id,
            caller_port,
            artifact_port,
            python=original_python,
        ) as first:
            pending = await get_waiting_task(a2a)
            finished = await send(a2a, "isolated runner", await get_waiting_task(a2a))
            assert finished.status.state == pb.TASK_STATE_COMPLETED

    # The old processes are closed. Restore the application database, result
    # and service identity from a backup, independent of the old relay key.
    started = monotonic()
    backup = home / "backup"
    backup.mkdir(mode=0o700)
    for filename in ("artifact", "tasks.sqlite", "calls"):
        shutil.copy2(original / filename, backup / filename)
    shutil.copytree(original / "peer", backup / "peer", ignore=shutil.ignore_patterns("rpc.sock"))
    restored = home / "restored"
    shutil.copytree(backup, restored)
    original.rename(home / "retired")
    (home / "relay-before").rename(home / "relay-retired")

    async with collaboration(
        node_binary,
        relay_binary,
        restored,
        home / "relay-after",
        caller_home,
        caller_id,
        caller_port,
        artifact_port,
    ) as replacement:
        assert replacement[0] == first[0]
        assert replacement[1].split("/p2p/")[-1] != first[1].split("/p2p/")[-1]
        async with httpx.AsyncClient(headers=AUTHORIZED, timeout=15, trust_env=False) as http:
            a2a = client(http, caller_port)
            pending_query = pb.GetTaskRequest(id=pending.id)
            finished_query = pb.GetTaskRequest(id=finished.id)
            http.headers["Authorization"] = "Bearer test-client-b"
            try:
                await a2a.get_task(pending_query)
            except TaskNotFoundError:
                pass
            else:
                raise AssertionError("wrong service subject could read the restored task")
            http.headers["Authorization"] = "Bearer test-client-a-rotated"
            waiting = await a2a.get_task(pending_query)
            assert waiting.status.state == pb.TASK_STATE_INPUT_REQUIRED
            assert waiting.id == pending.id and waiting.context_id == pending.context_id
            assert waiting.status.message.parts[0].text == QUESTION
            old_result = await a2a.get_task(finished_query)
            assert old_result.context_id == finished.context_id
            await verify_migrated_result(http, artifact_origin, old_result, home / "old-result")
            resumed = await send(a2a, "isolated runner", waiting)
            assert resumed.id == pending.id
            await verify_migrated_result(http, artifact_origin, resumed, home / "resumed-result")

        alternate_port = unused_port()
        alternate = import_route("/a2a", alternate_port, replacement[2])
        async with (
            daemon(node_binary, home / "unpaired", alternate, direct=False, relay_enabled=True),
            httpx.AsyncClient(timeout=12, trust_env=False) as http,
        ):
            blocked = await http.post(f"http://127.0.0.1:{alternate_port}/a2a", headers=AUTHORIZED)
            assert blocked.status_code == 403

    assert [json.loads(line) for line in (restored / "calls").read_text().splitlines()] == [
        {"task": pending.id, "resumed": False},
        {"task": finished.id, "resumed": False},
        {"task": finished.id, "resumed": True},
        {"task": pending.id, "resumed": True},
    ]
    before = (home / "retired" / "sdk.version").read_text()
    after = (restored / "sdk.version").read_text()
    assert after == version("a2a-sdk")
    if original_python:
        assert before != after, "Both services loaded the same A2A dependency"
    return {
        "originalSdk": before,
        "restoredSdk": after,
        "backupThroughChecksSeconds": round(monotonic() - started, 3),
        "owner": first[0],
        "completedBeforeMigration": finished.id,
        "resumedAfterMigration": pending.id,
        "replacementRelay": replacement[1],
        "oldArtifactAndResumedArtifactVerified": DIGEST,
        "unpaired": 403,
    }


async def main(node_binary, relay_binary, original_python=None):
    with TemporaryDirectory(prefix="aa-migrate-", dir="/tmp") as tmp:
        async with asyncio.timeout(140):
            return await probe(node_binary, relay_binary, Path(tmp), original_python)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify")
    check.add_argument("node", type=Path)
    check.add_argument("relay", type=Path)
    check.add_argument(
        "--original-python", type=Path, help="Alternate A2A SDK environment for the old owner"
    )
    server = commands.add_parser("serve")
    server.add_argument("home", type=Path)
    server.add_argument("port", type=int)
    server.add_argument("artifact_origin")
    args = parser.parse_args()
    if args.command == "serve":
        asyncio.run(serve(args.home, args.port, args.artifact_origin))
    else:
        if not __debug__ or (args.original_python and os.getenv("PYTHONPATH")):
            parser.error("Enable assertions and unset PYTHONPATH for a cross-version run")
        print(
            json.dumps(
                asyncio.run(main(args.node.resolve(), args.relay.resolve(), args.original_python))
            )
        )
