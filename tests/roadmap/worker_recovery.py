"""Interrupt an owner-side inventory worker before or after it commits the result."""

import argparse
import asyncio
import json
import socket
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.server.tasks import TaskUpdater
from a2a.types import a2a_pb2 as pb
from ambiguous_submission import request
from private_http import daemon, export, import_route, relay, serve, unused_port
from standard_protocols import Diagnosis, diagnosis_app, diagnosis_card, get_waiting_task

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples/10-private-service"))
from release_check import verify  # noqa: E402


def worker(job, bundle, expected, mode):
    # Restart is read-only. The supervisor never infers success from a partial file.
    committed = job / "result.json"
    if mode == "recover":
        print(committed.read_text() if committed.exists() else "null")
        return
    with (job / "dispatches").open("a") as log:
        print(job.name, file=log)
    report = verify(bundle, expected)
    partial = job / "pending"
    partial.write_text(json.dumps({"job": job.name, "report": report}))
    if mode == "after":
        partial.replace(committed)
    print("barrier", flush=True)
    sys.stdin.readline()


async def interrupt(job, bundle, expected, mode):
    cmd = [
        sys.executable,
        "-B",
        str(Path(__file__).resolve()),
        "worker",
        str(job),
        str(bundle),
        expected,
    ]
    child = await asyncio.create_subprocess_exec(
        *cmd, mode, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
    )
    try:
        assert await child.stdout.readline() == b"barrier\n"
    finally:
        if child.returncode is None:
            child.kill()
        await child.wait()
    assert child.returncode < 0
    replacement = await asyncio.create_subprocess_exec(
        *cmd, "recover", stdout=asyncio.subprocess.PIPE
    )
    output, _ = await replacement.communicate()
    assert replacement.returncode == 0
    assert (job / "dispatches").read_text().splitlines() == [job.name]
    return json.loads(output)


class Inventory(Diagnosis):
    def __init__(self, home, bundle, expected):
        super().__init__()
        self.home, self.bundle, self.expected = home, bundle, expected
        self.faults = iter(("before", "after"))

    async def execute(self, context, queue):
        if context.current_task is None:
            await super().execute(context, queue)
            return
        assert context.get_user_input() == "isolated runner"
        update = TaskUpdater(queue, context.task_id, context.context_id)
        await update.start_work()
        job = self.home / str(uuid4())
        job.mkdir()
        report = await interrupt(job, self.bundle, self.expected, next(self.faults))
        if report is None:
            await update.failed(
                pb.Message(
                    role=pb.ROLE_AGENT,
                    message_id=str(uuid4()),
                    parts=[pb.Part(text="Worker interrupted before result commit")],
                )
            )
            return
        assert report["job"] == job.name and report["report"]["verified"]
        await update.add_artifact([pb.Part(text=json.dumps(report))], name="inventory")
        await update.complete()


async def probe(home, bundle, expected, via_relay):
    node = bundle / "bin/agentanycastd"
    port = unused_port()
    card = diagnosis_card(f"http://127.0.0.1:{port}/a2a", "JSONRPC")
    app = diagnosis_app(card, "/rpc", executor=Inventory(home, bundle, expected))
    async with AsyncExitStack() as stack:
        sock = stack.enter_context(socket.socket())
        sock.bind(("127.0.0.1", 0))
        upstream = await stack.enter_async_context(serve(app, sock))
        binary = bundle / "bin/agentanycast-relay" if via_relay else None
        circuit = await stack.enter_async_context(relay(binary, home))
        async with daemon(node, home / "caller", direct=False) as (caller, _):
            pass
        owner, direct = await stack.enter_async_context(
            daemon(
                node,
                home / "owner",
                export("/a2a", upstream + "/rpc", caller),
                direct=not circuit,
                relay_enabled=via_relay,
                relay_address=circuit,
            )
        )
        peer = f"{circuit}/p2p-circuit/p2p/{owner}" if circuit else direct
        await stack.enter_async_context(
            daemon(
                node,
                home / "caller",
                import_route("/a2a", port, peer),
                direct=False,
                relay_enabled=via_relay,
            )
        )
        http = await stack.enter_async_context(
            httpx.AsyncClient(
                headers={"Authorization": "Bearer test-client-a"}, trust_env=False, timeout=20
            )
        )
        client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
        for state in (pb.TASK_STATE_FAILED, pb.TASK_STATE_COMPLETED):
            waiting = await get_waiting_task(client)
            answer = request("isolated runner", waiting.context_id, waiting.id)
            answer.configuration.return_immediately = True
            events = [event async for event in client.send_message(answer)]
            assert len(events) == 1 and events[0].task.id == waiting.id
            observed = []
            async with asyncio.timeout(25):
                while True:
                    result = await client.get_task(pb.GetTaskRequest(id=waiting.id))
                    assert result.context_id == waiting.context_id and result.id == waiting.id
                    observed.append(result.status.state)
                    if result.status.state in {pb.TASK_STATE_FAILED, pb.TASK_STATE_COMPLETED}:
                        break
                    await asyncio.sleep(0.15)
            assert pb.TASK_STATE_WORKING in observed and result.status.state == state, observed
            if state == pb.TASK_STATE_FAILED:
                assert not result.artifacts and "interrupted" in result.status.message.parts[0].text
            else:
                report = json.loads(result.artifacts[0].parts[0].text)
                assert report["report"]["verified"] and report["report"]["manifest"] == expected
            print(
                json.dumps(
                    {
                        "task": waiting.id,
                        "status": pb.TaskState.Name(state),
                        "redispatches": 0,
                        "relay": via_relay,
                    }
                )
            )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    child = modes.add_parser("worker")
    child.add_argument("job", type=Path)
    test = modes.add_parser("verify")
    for command in (child, test):
        command.add_argument("bundle", type=Path)
        command.add_argument("expected")
    child.add_argument("mode", choices=("before", "after", "recover"))
    test.add_argument("--relay", action="store_true")
    args = parser.parse_args()
    if args.action == "worker":
        worker(args.job, args.bundle, args.expected, args.mode)
    else:
        with TemporaryDirectory(prefix="aa-job-", dir="/tmp") as folder:
            async with asyncio.timeout(80):
                await probe(Path(folder), args.bundle, args.expected, args.relay)


if __name__ == "__main__":
    asyncio.run(main())
