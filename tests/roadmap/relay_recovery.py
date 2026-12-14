"""Recover one standard A2A task and a large result after a relay outage."""

import argparse
import asyncio
from contextlib import AsyncExitStack
import hashlib
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.client.errors import A2AClientError
from a2a.types import a2a_pb2 as pb
from starlette.responses import FileResponse, Response
from starlette.routing import Route

from agentanycast.artifacts import download_artifact
from private_http import daemon, export, import_route, relay, serve, unused_port
from standard_protocols import Diagnosis, diagnosis_app, diagnosis_card, get_waiting_task, send


class TrackedDiagnosis(Diagnosis):
    def __init__(self, artifact_url, payload, digest):
        super().__init__(
            [pb.Part(url=artifact_url, media_type="application/octet-stream")],
            {"size": len(payload), "sha256": digest},
        )
        self.submissions = 0
        self.answers = 0

    async def execute(self, context, queue):
        if context.current_task is None:
            self.submissions += 1
        else:
            self.answers += 1
        await super().execute(context, queue)


async def wait_for_new_reservation(log: Path):
    async with asyncio.timeout(25):
        while log.read_text().count('"msg":"relay reserved"') < 2:
            await asyncio.sleep(0.05)


async def verify_recovery(binary, relay_binary, home, caller, owner_routes, card, artifact_port):
    relay_port = unused_port()
    async with AsyncExitStack() as running, AsyncExitStack() as initial_relay:
        address = await initial_relay.enter_async_context(relay(relay_binary, home, relay_port))
        owner, _ = await running.enter_async_context(
            daemon(binary, home / "owner", owner_routes, relay_address=address,
                   relay_enabled=True, direct=False)
        )
        circuit = f"{address}/p2p-circuit/p2p/{owner}"
        call_port = httpx.URL(card.supported_interfaces[0].url).port
        imports = import_route("/a2a", call_port, circuit) + import_route("/artifact", artifact_port, circuit)
        came_back, _ = await running.enter_async_context(
            daemon(binary, home / "caller", imports, relay_enabled=True, direct=False)
        )
        assert came_back == caller
        async with httpx.AsyncClient(
            headers={"Authorization": "Bearer test-client-a"}, timeout=15, trust_env=False
        ) as http:
            client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
            waiting = await get_waiting_task(client)
            task_query = pb.GetTaskRequest(id=waiting.id)
            await initial_relay.aclose()
            try:
                await client.get_task(task_query)
            except A2AClientError as exc:
                assert "502" in str(exc), exc
            else:
                raise AssertionError("the task endpoint remained reachable with the relay stopped")

            restarted = await running.enter_async_context(relay(relay_binary, home, relay_port))
            assert restarted == address
            await wait_for_new_reservation(home / "owner" / "logs")
            restored = await client.get_task(task_query)
            assert restored.id == waiting.id and restored.context_id == waiting.context_id
            assert restored.status.state == pb.TASK_STATE_INPUT_REQUIRED, restored
            completed = await send(client, "isolated runner", restored)
            assert completed.id == waiting.id and completed.status.state == pb.TASK_STATE_COMPLETED
            artifact = (await client.get_task(task_query)).artifacts[0]
            artifact_origin = f"http://127.0.0.1:{artifact_port}"
            reference = artifact.parts[0].url
            assert reference == f"{artifact_origin}/artifact"
            async with httpx.AsyncClient(base_url=artifact_origin, timeout=15, trust_env=False) as data:
                assert (await data.get("/artifact", headers={"Range": "bytes=0-0"})).status_code == 401
                data.headers["Authorization"] = "Bearer test-client-b"
                assert (await data.get("/artifact", headers={"Range": "bytes=0-0"})).status_code == 403
                data.headers["Authorization"] = "Bearer test-client-a"
                target = await download_artifact(
                    data, reference, home / "download",
                    size=int(artifact.metadata["size"]), sha256=artifact.metadata["sha256"],
                )

            connection_log = (home / "caller" / "logs").read_text().splitlines()
            owner_connections = [
                entry for line in connection_log if (entry := json.loads(line)).get("msg")
                == "peer connected" and entry["peer"] == owner
            ]
            assert len(owner_connections) >= 3 and all(
                entry["transport"] == "relay" for entry in owner_connections
            ), owner_connections
            return waiting.id, target, len(owner_connections)


async def probe(binary, relay_binary, home, size):
    # Exceed the default 128 KiB per direction circuit budget. Nonuniform
    # contents make reordered or repeated ranges visible to the SHA-256 check.
    payload = hashlib.shake_256(b"agentanycast relay acceptance fixture").digest(size)
    digest = hashlib.sha256(payload).hexdigest()
    (home / "source").write_bytes(payload)
    call_port, artifact_port = unused_port(), unused_port()
    card = diagnosis_card(f"http://127.0.0.1:{call_port}/a2a", "JSONRPC")
    artifact_origin = f"http://127.0.0.1:{artifact_port}"
    reference = f"{artifact_origin}/artifact"
    executor = TrackedDiagnosis(reference, payload, digest)

    async def artifact(request):
        if request.user.display_name != "client-a":
            return Response(status_code=403)
        return FileResponse(home / "source")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        app = diagnosis_app(
            card, "/rpc", executor=executor, extra_routes=[Route("/file", artifact)]
        )
        async with serve(app, listener) as upstream:
            async with daemon(binary, home / "caller") as (caller, _):
                pass
            routes = export("/a2a", upstream + "/rpc", caller) + export(
                "/artifact", upstream + "/file", caller
            )
            task_id, target, circuit_count = await verify_recovery(
                binary, relay_binary, home, caller, routes, card, artifact_port
            )
    assert target.read_bytes() == payload
    assert not list(home.glob(".download.*.part"))
    assert executor.submissions == executor.answers == 1
    return {
        "taskId": task_id, "submissions": executor.submissions, "answers": executor.answers,
        "relayOutage": "502; original task resumed after reservation refreshed",
        "circuitConnections": circuit_count, "bytes": len(payload), "sha256": digest,
    }


async def main(binary, relay_binary, size, timeout):
    with TemporaryDirectory(prefix="aa-recovery-", dir="/tmp") as tmp:
        async with asyncio.timeout(timeout):
            print(json.dumps(await probe(binary, relay_binary, Path(tmp), size)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("daemon", type=Path)
    parser.add_argument("relay", type=Path)
    parser.add_argument("--bytes", type=int, default=512 * 1024)
    parser.add_argument("--timeout", type=float, default=90)
    args = parser.parse_args()
    if args.bytes <= 128 * 1024 or args.timeout <= 0:
        parser.error("choose a positive timeout and a result larger than one relay circuit")
    asyncio.run(main(args.daemon.resolve(), args.relay.resolve(), args.bytes, args.timeout))
