"""Verify durable owner-side receipts through actual A2A service crashes."""

import argparse
import asyncio
import json
import time
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
import uvicorn
from a2a.client import ClientConfig, ClientFactory
from a2a.client.errors import A2AClientError
from a2a.plugins import sequential
from a2a.server.tasks import DatabaseTaskStore, TaskUpdater
from a2a.types import a2a_pb2 as pb
from a2a.utils.errors import InternalError, InvalidParamsError, TaskNotFoundError
from a2a.utils.task import apply_history_length
from agentanycast.a2a_receipts import A2ASubmissionReceipts, AuthorizedIntent
from agentanycast.a2a_recovery import A2ACallJournal
from ambiguous_submission import request
from private_http import daemon, export, import_route, relay, serve_process, unused_port
from sqlalchemy.ext.asyncio import create_async_engine
from standard_protocols import EVIDENCE, Diagnosis, diagnosis_app, diagnosis_card, send

RETRY_WINDOW = 12
ANSWER_WINDOW = 300


class DurableDiagnosis(Diagnosis):
    def __init__(self, home, fault):
        super().__init__()
        self.home = home
        self.fault = fault

    async def execute(self, context, queue):
        with (self.home / "executions").open("a") as log:
            print(context.message.message_id, file=log)
        if self.fault == "before-commit":
            (self.home / "at-fault").touch()
            await asyncio.Future()
        # Advance only the fixture's business clock. Protocol receipts still
        # use wall time so a rejected answer can itself be safely retried.
        now = int((self.home / "business-clock").read_text())
        if context.current_task is None:
            with (self.home / "deadlines").open("a") as log:
                print(json.dumps([context.task_id, now + ANSWER_WINDOW]), file=log)
        else:
            deadlines = dict(map(json.loads, (self.home / "deadlines").read_text().splitlines()))
            if now >= deadlines[context.task_id]:
                await TaskUpdater(queue, context.task_id, context.context_id).reject(
                    pb.Message(
                        role=pb.ROLE_AGENT,
                        message_id=str(uuid4()),
                        parts=[pb.Part(text="Answer window expired")],
                    )
                )
                return
        await super().execute(context, queue)

    async def result(self):
        with (self.home / "business-actions").open("a") as log:
            print("diagnosis", file=log)
        return await super().result()


async def serve(home, port, fault):
    engine = create_async_engine(f"sqlite+aiosqlite:///{home / 'tasks.sqlite'}")
    store = DatabaseTaskStore(engine)

    async def authorize(params, context):
        subject = context.user.user_name
        if context.tenant or (home / f"deny-{subject}").exists():
            raise InvalidParamsError("The application grant is denied")
        return AuthorizedIntent(
            subject,
            "",
            "diagnose",
            (home / "contract").read_text(),
            {"data_scope": "synthetic-diagnostics"},
        )

    async def lookup(query, context):
        task = await store.get(query.id, context)
        return apply_history_length(task, query) if task else None

    receipts = A2ASubmissionReceipts(
        home / "receipts.sqlite",
        service_id="diagnosis-owner",
        authorize=authorize,
        get_task=lookup,
        retry_window_seconds=RETRY_WINDOW,
    )
    card = diagnosis_card(f"http://127.0.0.1:{port}/a2a", "JSONRPC")
    app = diagnosis_app(
        card,
        "/a2a",
        executor=DurableDiagnosis(home, fault),
        task_store=store,
        plugins=sequential(receipts),
    )

    async def faulted_reply(scope, receive, downstream):
        async def hold(event):
            if event["type"] == "http.response.start":
                assert event["status"] == 200
                (home / "at-fault").touch()
                await asyncio.Future()
            await downstream(event)

        delay = fault == "after-commit" and scope["type"] == "http"
        await app(scope, receive, hold if delay else downstream)

    try:
        await store.initialize()
        await uvicorn.Server(
            uvicorn.Config(faulted_reply, host="127.0.0.1", port=port)
        ).serve()
    finally:
        await engine.dispose()


async def submit(client, outgoing):
    events = [event async for event in client.send_message(outgoing)]
    assert len(events) == 1 and events[0].HasField("task")
    return events[0].task


async def crash_during_submission(home, port, fault, submit_losing_response):
    marker = home / "at-fault"
    marker.unlink(missing_ok=True)
    async with serve_process(Path(__file__).resolve(), home, port, fault) as process:
        async with asyncio.TaskGroup() as actions:
            started = actions.create_task(submit_losing_response())
            async with asyncio.timeout(10):
                while not marker.exists():
                    assert not started.done(), "submission ended before the fault"
                    await asyncio.sleep(0.03)
            process.kill()
            await process.wait()
    return started.result()


async def expect_error(error, client, outgoing, contains=""):
    try:
        await submit(client, outgoing)
    except error as exception:
        assert contains in str(exception), exception
    else:
        raise AssertionError(f"Expected {error.__name__}")


async def verify_replay(home, port, client, http):
    original = request("Run the diagnostic.", str(uuid4()))
    journal_path = home / "client.sqlite"
    scope = {"service_id": "diagnosis-owner", "subject_id": "client-a"}
    journal = A2ACallJournal(journal_path, client, **scope)
    unknown = await crash_during_submission(
        home, port, "after-commit", lambda: journal.submit(original)
    )
    assert unknown.invocation.acknowledgement == "unknown"
    after_window = time.monotonic() + RETRY_WINDOW + 0.05
    async with serve_process(Path(__file__).resolve(), home, port, "none"):
        http.headers["Authorization"] = "Bearer test-client-a-rotated"
        reopened = A2ACallJournal(
            journal_path, client, allow_idempotent_retry=True, **scope
        )
        restored = (await reopened.retry_idempotent(original)).task
        assert restored is not None
        assert restored.context_id == original.message.context_id
        assert restored.status.state == pb.TASK_STATE_INPUT_REQUIRED
        assert (home / "executions").read_text().splitlines() == [
            original.message.message_id
        ]

        http.headers["Authorization"] = "Bearer test-client-b"
        try:
            await client.get_task(pb.GetTaskRequest(id=restored.id))
        except TaskNotFoundError:
            pass
        else:
            raise AssertionError(
                "another subject could read the task referenced by a receipt"
            )
        http.headers["Authorization"] = "Bearer test-client-a-rotated"

        revoked = home / "deny-client-a"
        revoked.touch()
        await expect_error(InvalidParamsError, client, original, "grant is denied")
        revoked.unlink()
        changed = pb.SendMessageRequest()
        changed.CopyFrom(original)
        changed.message.parts[0].text = "Use a different environment."
        await expect_error(InvalidParamsError, client, changed, "different intent")
        contract = home / "contract"
        contract.write_text("v2")
        await expect_error(InvalidParamsError, client, original, "different intent")
        contract.write_text("v1")

        finished = await send(client, "isolated runner", restored)
        latest = await submit(client, original)
        assert finished.id == latest.id == restored.id
        assert latest.status.state == pb.TASK_STATE_COMPLETED
        assert latest.artifacts[0].parts[0].text == EVIDENCE
        await asyncio.sleep(max(0.0, after_window - time.monotonic()))
        await expect_error(InvalidParamsError, client, original, "retry window")
        assert (
            await client.get_task(pb.GetTaskRequest(id=latest.id))
        ).id == restored.id
    executions = (home / "executions").read_text().splitlines()
    assert len(executions) == 2 and executions[0] == original.message.message_id

    pending = request("Run the diagnostic.", str(uuid4()))
    await crash_during_submission(
        home,
        port,
        "before-commit",
        lambda: expect_error(A2AClientError, client, pending),
    )
    async with serve_process(Path(__file__).resolve(), home, port, "none"):
        await expect_error(InternalError, client, pending, "outcome is unknown")
    assert (home / "executions").read_text().splitlines() == [
        *executions,
        pending.message.message_id,
    ]
    return restored.id


async def verify_late_answer(home, port, client):
    server = Path(__file__).resolve()
    async with serve_process(server, home, port, "none"):
        waiting = await send(client, "Run the diagnostic.")
        assert waiting.status.state == pb.TASK_STATE_INPUT_REQUIRED
    (home / "business-clock").write_text(str(ANSWER_WINDOW))
    answer = request("isolated runner", waiting.context_id, waiting.id)
    async with serve_process(server, home, port, "none"):
        pending = await client.list_tasks(pb.ListTasksRequest(status=pb.TASK_STATE_INPUT_REQUIRED))
        assert waiting.id in {item.id for item in pending.tasks}
        rejected = await submit(client, answer)
        assert rejected.id == waiting.id and rejected.status.state == pb.TASK_STATE_REJECTED
        assert rejected.status.message.parts[0].text == "Answer window expired"
    async with serve_process(server, home, port, "none"):
        duplicate = await submit(client, answer)
        assert duplicate.id == waiting.id and duplicate.context_id == waiting.context_id
        assert duplicate.status.state == pb.TASK_STATE_REJECTED and not duplicate.artifacts
        pending = await client.list_tasks(pb.ListTasksRequest(status=pb.TASK_STATE_INPUT_REQUIRED))
        assert waiting.id not in {item.id for item in pending.tasks}
    assert (home / "executions").read_text().splitlines().count(answer.message.message_id) == 1
    assert (home / "business-actions").read_text().splitlines() == ["diagnosis"]
    return waiting.id


async def verify(node, relay_binary, home):
    (home / "business-clock").write_text("0")
    (home / "contract").write_text("v1")
    service_port, caller_port = unused_port(), unused_port()
    endpoint = f"http://127.0.0.1:{caller_port}/a2a"
    async with AsyncExitStack() as running:
        relay_address = await running.enter_async_context(relay(relay_binary, home))
        async with daemon(node, home / "caller", direct=False) as (caller, _):
            pass
        owner, direct = await running.enter_async_context(
            daemon(
                node,
                home / "owner",
                export("/a2a", f"http://127.0.0.1:{service_port}/a2a", caller),
                relay_address=relay_address,
                relay_enabled=bool(relay_address),
                direct=not relay_address,
            )
        )
        target = f"{relay_address}/p2p-circuit/p2p/{owner}" if relay_address else direct
        await running.enter_async_context(
            daemon(
                node,
                home / "caller",
                import_route("/a2a", caller_port, target),
                relay_enabled=bool(relay_address),
                direct=False,
            )
        )
        async with httpx.AsyncClient(
            headers={"Authorization": "Bearer test-client-a"},
            timeout=12,
            trust_env=False,
        ) as http:
            client = ClientFactory(
                ClientConfig(httpx_client=http, streaming=False)
            ).create(diagnosis_card(endpoint, "JSONRPC"))
            task = await verify_replay(home, service_port, client, http)
            late = await verify_late_answer(home, service_port, client)
    print(
        json.dumps(
            {
                "originalTask": task,
                "expiredAnswerTask": late,
                "executionRedispatches": 0,
                "expiredRejected": True,
                "pendingAfterCrash": True,
                "connection": "relay" if relay_binary else "direct",
            }
        )
    )


async def main(node, relay_binary):
    with TemporaryDirectory(prefix="aa-receipt-", dir="/tmp") as tmp:
        async with asyncio.timeout(80):
            await verify(node, relay_binary, Path(tmp))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    probe = actions.add_parser("verify")
    probe.add_argument("node", type=Path)
    probe.add_argument("--relay", type=Path)
    server = actions.add_parser("serve")
    server.add_argument("home", type=Path)
    server.add_argument("port", type=int)
    server.add_argument("fault")
    args = parser.parse_args()
    if args.action == "serve":
        asyncio.run(serve(args.home, args.port, args.fault))
    else:
        asyncio.run(
            main(args.node.resolve(), args.relay.resolve() if args.relay else None)
        )
