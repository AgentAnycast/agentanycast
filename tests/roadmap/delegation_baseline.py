"""S0 control: compare native lookup, unlinked journals and optional receipts on loopback."""

import asyncio
import json
import os
import socket
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

import httpx
from a2a.utils.errors import TaskNotFoundError

from private_http import serve
from standard_protocols import (
    EVIDENCE,
    QUESTION,
    ClientConfig,
    ClientFactory,
    Diagnosis,
    diagnosis_app,
    diagnosis_card,
    pb,
    send,
)


class Count(Diagnosis):
    def __init__(self):
        super().__init__()
        self.events = []

    async def execute(self, context, queue):
        self.events.append((context.message.message_id, context.task_id))
        await super().execute(context, queue)


async def main(with_receipts):
    print("owner receipt plugin:", with_receipts)
    with socket.socket() as s, tempfile.TemporaryDirectory() as d:
        s.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{s.getsockname()[1]}/a2a"
        card = diagnosis_card(url, "JSONRPC")
        service = Count()
        from a2a.plugins import sequential
        from a2a.server.tasks import InMemoryTaskStore
        from a2a.utils.task import apply_history_length

        store = InMemoryTaskStore()
        plugins = None
        if with_receipts:
            from agentanycast.a2a_receipts import (
                A2ASubmissionReceipts,
                AuthorizedIntent,
            )

            async def authorize(params, context):
                return AuthorizedIntent(
                    context.user.user_name, "", "diagnose", "1", {"example": "only"}
                )

            async def lookup(query, context):
                t = await store.get(query.id, context)
                return apply_history_length(t, query) if t else None

            plugins = sequential(
                A2ASubmissionReceipts(
                    Path(d) / "receipts.db",
                    service_id="fixture/a2a",
                    authorize=authorize,
                    get_task=lookup,
                    retry_window_seconds=300,
                )
            )
        app = diagnosis_app(
            card, "/a2a", executor=service, task_store=store, plugins=plugins
        )

        def session(token):
            return httpx.AsyncClient(
                headers={"Authorization": "Bearer test-client-a" + token},
                trust_env=False,
            )

        def connect(http):
            return ClientFactory(
                ClientConfig(httpx_client=http, streaming=False)
            ).create(card)

        text = "Run the diagnostic."

        async def raw(client, req):
            events = [e async for e in client.send_message(req)]
            task = events[0].task
            assert task.status.message.parts[0].text == QUESTION
            return task.id

        async def invoke(journal, *args, failed=False):
            proc = await asyncio.create_subprocess_exec(
                str(Path(sys.executable).with_name("agentanycast")),
                "task",
                *args,
                env=dict(
                    {
                        k: v
                        for k, v in os.environ.items()
                        if not k.startswith("AGENTANYCAST_")
                    },
                    AGENTANYCAST_A2A_URL=url,
                    AGENTANYCAST_A2A_TOKEN="test-client-a",
                    AGENTANYCAST_A2A_SERVICE="fixture/a2a",
                    AGENTANYCAST_A2A_SUBJECT="client-a",
                    AGENTANYCAST_A2A_JOURNAL=str(Path(d) / journal),
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await proc.communicate()
            if failed:
                assert (
                    proc.returncode
                    and b"Unknown message ID in the local journal" in err
                ), (out, err)
                return err.decode().strip()
            assert proc.returncode == 0, (out, err)
            return json.loads(out)

        async def cli(journal, mid):
            return (await invoke(journal, "submit", mid, "--text", text))["task"]["id"]

        async with serve(app, s):
            context = str(uuid4())
            req = pb.SendMessageRequest(
                message=pb.Message(
                    role=pb.ROLE_USER,
                    message_id="first",
                    context_id=context,
                    parts=[pb.Part(text=text)],
                )
            )
            async with session("") as http:
                first = await raw(connect(http), req)
            async with httpx.AsyncClient(
                headers={"Authorization": "Bearer test-client-b"}, trust_env=False
            ) as other:
                try:
                    await connect(other).get_task(pb.GetTaskRequest(id=first))
                except TaskNotFoundError:
                    print("other subject denied", first)
                else:
                    raise AssertionError("another subject could read the task")
            async with session("-rotated") as http:
                client = connect(http)
                listing = await client.list_tasks(
                    pb.ListTasksRequest(context_id=context, history_length=50)
                )
                found = [
                    t
                    for t in listing.tasks
                    if any(m.message_id == "first" for m in t.history)
                ]
                assert len(found) == 1 and found[0].id == first
                complete = await send(client, "isolated runner", found[0])
                assert (
                    complete.id == first
                    and complete.artifacts[0].parts[0].text == EVIDENCE
                )
                print("raw lookup, rotate and finish", first, len(service.events))
                req.message.message_id = "second"
                req.message.context_id = str(uuid4())
                start = len(service.events)
                r1, r2 = await raw(client, req), await raw(client, req)
                print("raw resend", r1, r2, len(service.events) - start)
                assert (r1 == r2) == with_receipts and len(
                    service.events
                ) - start == 2 - int(with_receipts)
            start = len(service.events)
            task = await cli("one.db", "third")
            assert (
                await cli("one.db", "third") == task
                and len(service.events) == start + 1
            )
            print("same journal same id", task, 1)
            for journal, expected in [("one.db", "third"), ("two.db", None)]:
                pending = (await invoke(journal, "pending"))["pending"]
                matches = [x for x in pending if x["task"]["id"] == task]
                assert len(matches) == 1 and matches[0]["replyTo"] == expected
                print(journal, "pending", task, "replyTo", expected)
            reason = await invoke(
                "two.db",
                "answer",
                "reply",
                "--reply-to",
                "third",
                "--text",
                "isolated runner",
                failed=True,
            )
            assert len(service.events) == start + 1
            print("new journal answer blocked", reason)
            second = await cli("two.db", "third")
            print(
                "new journal same id",
                second,
                "additional calls",
                len(service.events) - start - 1,
            )
            assert (task == second) == with_receipts and len(
                service.events
            ) - start == 2 - int(with_receipts)
            before = len(service.events)
            fresh = await cli("one.db", "fourth")
            assert fresh not in (task, second) and len(service.events) == before + 1
            print(
                "same journal new id",
                fresh,
                "additional calls",
                len(service.events) - before,
            )
            print("all handler events", service.events)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    asyncio.run(main(False))
    asyncio.run(main(True))
