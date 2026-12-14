"""Check a staged release over a full circuit lifetime and recover its binary after restart."""

import argparse
import asyncio
import json
import os
import socket
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.server.tasks import TaskUpdater
from a2a.types import a2a_pb2 as pb
from agentanycast.a2a_recovery import A2ACallJournal
from agentanycast.artifacts import download_artifact
from ambiguous_submission import request
from build_preview import digest
from private_http import daemon, export, import_route, relay, serve, unused_port
from relay_recovery import wait_for_new_reservation
from standard_protocols import Diagnosis, diagnosis_app, diagnosis_card
from starlette.responses import FileResponse, Response
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples/10-private-service"))
from release_check import verify

BUDGET = 4 * 1024 * 1024


class Release(Diagnosis):
    def __init__(self, bundle, expected, origin, duration):
        self.bundle = bundle
        self.expected = expected
        self.origin = origin
        self.duration = duration
        self.calls = []
        self.started = asyncio.Event()
        self.ready = asyncio.Event()
        self.samples = 0
        self.binary = bundle / "bin/agentanycastd"

    async def execute(self, context, queue):
        self.calls.append(context.message.message_id)
        if context.current_task is None:
            await super().execute(context, queue)
            return
        assert context.get_user_input() == "isolated runner"
        update = TaskUpdater(queue, context.task_id, context.context_id)
        await update.start_work()
        self.begin = time.monotonic()
        self.started.set()
        while True:
            report = await asyncio.to_thread(verify, self.bundle, self.expected)
            if not report["verified"]:
                await update.failed()
                return
            self.samples += 1
            elapsed = time.monotonic() - self.begin
            if elapsed >= self.duration:
                break
            await asyncio.sleep(min(10, self.duration - elapsed))
        self.elapsed = elapsed
        await update.add_artifact(
            [pb.Part(url=self.origin + "/artifact", media_type="application/octet-stream")],
            name="agentanycastd",
            metadata={
                "size": self.binary.stat().st_size,
                "sha256": digest(self.binary),
                "manifest": self.expected,
                "samples": self.samples,
            },
        )
        self.ready.set()
        await update.complete()


def connections(log, owner):
    events = [json.loads(line) for line in log.read_text().splitlines()]
    return [e for e in events if e.get("peer") == owner and e["msg"] == "peer connected"]


async def task_cli(home, url, owner, message_id, *options, token=None, denied=False):
    proc = await asyncio.create_subprocess_exec(
        str(Path(sys.executable).with_name("agentanycast")),
        "task",
        "fetch" if options else "show",
        message_id,
        *options,
        env=dict(
            os.environ,
            AGENTANYCAST_A2A_URL=url,
            AGENTANYCAST_ARTIFACT_URL=url.removesuffix("/a2a") + "/artifact",
            AGENTANYCAST_ARTIFACT_TOKEN=token or "",
            AGENTANYCAST_A2A_SERVICE=owner + "/a2a",
            AGENTANYCAST_A2A_SUBJECT="client-a",
            AGENTANYCAST_A2A_TOKEN="test-client-a-rotated",
            AGENTANYCAST_A2A_JOURNAL=str(home / "calls.sqlite"),
        ),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, error = await proc.communicate()
    assert proc.returncode == int(denied), (output, error)
    return json.loads(output)


async def run(bundle, expected, home, duration, cli_fetch=False):
    binary = bundle / "bin/agentanycastd"
    relay_binary = bundle / "bin/agentanycast-relay"
    port, relay_port = unused_port(), unused_port()
    origin = f"http://127.0.0.1:{port}"
    card = diagnosis_card(origin + "/a2a", "JSONRPC")
    job = Release(bundle, expected, origin, duration)
    ranges = []

    async def artifact(req):
        if req.user.display_name != "client-a":
            return Response(status_code=403)
        if not job.ready.is_set():
            return Response(status_code=404)
        ranges.append(req.headers["range"])
        return FileResponse(binary)

    async with AsyncExitStack() as stack, AsyncExitStack() as first:
        sock = stack.enter_context(socket.socket())
        sock.bind(("127.0.0.1", 0))
        app = diagnosis_app(card, "/rpc", executor=job, extra_routes=[Route("/file", artifact)])
        upstream = await stack.enter_async_context(serve(app, sock))
        async with daemon(binary, home / "caller", direct=False) as (caller, _):
            pass

        def circuit():
            return relay(relay_binary, home, relay_port, circuit_bytes=BUDGET)

        address = await first.enter_async_context(circuit())
        routes = export("/a2a", upstream + "/rpc", caller) + export(
            "/artifact", upstream + "/file", caller
        )
        owner, _ = await stack.enter_async_context(
            daemon(
                binary,
                home / "owner",
                routes,
                relay_address=address,
                relay_enabled=True,
                direct=False,
            )
        )
        log = home / "owner/logs"
        reservation = next(
            e
            for line in log.read_text().splitlines()
            if (e := json.loads(line)).get("msg") == "relay reserved"
        )
        limit = reservation["circuit_limit"] / 1e9
        assert limit == 120 and reservation["byte_limit"] == BUDGET
        peer = f"{address}/p2p-circuit/p2p/{owner}"
        imports = "".join(import_route(path, port, peer) for path in ("/a2a", "/artifact"))

        def gateway():
            return daemon(binary, home / "caller", imports, direct=False, relay_enabled=True)

        caller_log = home / "caller/logs"
        initial = request(
            "Check the release inventory and return the approved binary.", str(uuid4())
        )
        async with gateway() as (identity, _):
            assert identity == caller
            async with httpx.AsyncClient(
                headers={"Authorization": "Bearer test-client-a"}, trust_env=False, timeout=15
            ) as http:
                client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(
                    card
                )
                calls = A2ACallJournal(
                    home / "calls.sqlite", client, service_id=owner + "/a2a", subject_id="client-a"
                )
                waiting = (await calls.submit(initial)).task
                assert waiting.status.state == pb.TASK_STATE_INPUT_REQUIRED
                answer = request("isolated runner", waiting.context_id, waiting.id)
                answer.configuration.return_immediately = True
                accepted = await calls.submit(answer)
                assert accepted.task.id == waiting.id
                await job.started.wait()
                print(json.dumps({"started": waiting.id, "circuitSeconds": limit}), flush=True)
                await asyncio.sleep(limit + 2)
                async with asyncio.timeout(5):
                    while not any(
                        e.get("msg") == "peer disconnected" and e.get("peer") == owner
                        for line in caller_log.read_text().splitlines()
                        if (e := json.loads(line))
                    ):
                        await asyncio.sleep(0.1)
                working = await calls.recover(initial.message.message_id)
                assert (
                    working.task.id == waiting.id
                    and working.task.status.state == pb.TASK_STATE_WORKING
                )
                prior = connections(caller_log, owner)
                assert len(prior) >= 2
                await first.aclose()
                outage = await calls.recover(initial.message.message_id)
                assert outage.task is None and outage.invocation.task_id == waiting.id
        print(json.dumps({"offline": waiting.id, "samples": job.samples}), flush=True)
        assert not job.ready.is_set()
        before = job.samples
        await job.ready.wait()
        assert job.samples > before
        restarted = await stack.enter_async_context(circuit())
        assert restarted == address
        await wait_for_new_reservation(log)
        reopened, _ = await stack.enter_async_context(gateway())
        assert reopened == caller
        args = (home, origin + "/a2a", owner, initial.message.message_id)
        completed = (await task_cli(*args))["task"]
        assert completed["id"] == waiting.id and completed["contextId"] == waiting.context_id
        assert completed["status"]["state"] == "TASK_STATE_COMPLETED", completed
        item = completed["artifacts"][0]
        meta = item["metadata"]
        assert meta["manifest"] == expected and meta["samples"] == job.samples
        assert meta["sha256"] == digest(binary) and meta["size"] > 16 * 1024**2
        reference = item["parts"][0]["url"]
        assert reference == origin + "/artifact"
        async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=15) as data:
            data.headers["Authorization"] = "Bearer test-client-b"
            assert (await data.get("/artifact", headers={"Range": "bytes=0-0"})).status_code == 403
            target = home / "download"
            if cli_fetch:
                options = (
                    "--artifact-id",
                    item["artifactId"],
                    "--output",
                    str(target),
                    "--max-bytes",
                    str(binary.stat().st_size),
                )
                refused = await task_cli(*args, *options, token="test-client-b", denied=True)
                assert "403" in refused["error"] and not target.exists(), refused
                start = time.monotonic()
                saved = await task_cli(*args, *options, token="test-client-a-rotated")
                assert saved["taskId"] == waiting.id and saved["sha256"] == meta["sha256"]
                assert saved["bytes"] == binary.stat().st_size
            else:
                data.headers["Authorization"] = "Bearer test-client-a-rotated"
                start = time.monotonic()
                await download_artifact(
                    data,
                    reference,
                    target,
                    size=int(meta["size"]),
                    sha256=meta["sha256"],
                    chunk_size=256 * 1024,
                )
            seconds = time.monotonic() - start
        assert digest(target) == digest(binary) and not list(home.glob("*.part"))
        assert job.calls == [initial.message.message_id, answer.message.message_id]
        after = connections(caller_log, owner)
        assert len(after) > 1 and all("/p2p-circuit" in e["addr"] for e in prior + after)
        return {
            "task": waiting.id,
            "seconds": round(job.elapsed, 2),
            "samples": job.samples,
            "submissions": 1,
            "answers": 1,
            "bytes": target.stat().st_size,
            "sha256": digest(target),
            "circuitsBeforeRestart": len(prior),
            "circuitsAfterRestart": len(after),
            "rangeRequests": len(ranges),
            "cliFetch": cli_fetch,
            "transferSeconds": round(seconds, 2),
        }


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("expected")
    parser.add_argument("--cli-fetch", action="store_true")
    args = parser.parse_args()
    assert verify(args.bundle, args.expected)["verified"]
    with TemporaryDirectory(dir="/tmp", prefix="aa-long-") as tmp:
        async with asyncio.timeout(330):
            result = await run(args.bundle, args.expected, Path(tmp), 155, args.cli_fetch)
    assert not Path(tmp).exists()
    print(json.dumps(result))


if __name__ == "__main__":
    asyncio.run(main())
