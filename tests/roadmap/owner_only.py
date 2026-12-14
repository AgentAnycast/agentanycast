"""Run in a disposable venv with the receipt wheel and standard SDK, no project client."""

import asyncio
import importlib.util
import json
import shutil
import socket
import sqlite3
from contextlib import AsyncExitStack, asynccontextmanager, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.plugins import sequential
from a2a.server.tasks import DatabaseTaskStore
from a2a.types import a2a_pb2 as pb
from a2a.utils.errors import InternalError, InvalidParamsError
from a2a.utils.task import apply_history_length
from agentanycast_receipts import A2ASubmissionReceipts, AuthorizedIntent
from sqlalchemy.ext.asyncio import create_async_engine

from private_http import serve
from service_check import probe
from standard_protocols import Diagnosis, diagnosis_app, diagnosis_card


class Business(Diagnosis):
    def __init__(self):
        super().__init__()
        self.accepted = 0
        self.actions = 0
        self.denied = False
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def execute(self, context, queue):
        self.accepted += 1
        await super().execute(context, queue)

    async def result(self):
        self.actions += 1
        self.started.set()
        await asyncio.wait_for(self.release.wait(), 15)
        return await super().result()

    async def authorize(self, params, ctx):
        if self.denied or ctx.user.user_name != "client-a" or ctx.tenant:
            raise InvalidParamsError("grant denied")
        return AuthorizedIntent("client-a", "", "diagnose", "1", {"scope": "fixture"})


@asynccontextmanager
async def service(folder, business):
    engine = create_async_engine(f"sqlite+aiosqlite:///{folder / 'tasks.db'}")
    store = DatabaseTaskStore(engine)
    try:
        await store.initialize()

        async def lookup(query, context):
            task = await store.get(query.id, context)
            return apply_history_length(task, query) if task else None

        plugin = A2ASubmissionReceipts(
            folder / "receipts.db",
            service_id="service",
            authorize=business.authorize,
            get_task=lookup,
            retry_window_seconds=300,
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{sock.getsockname()[1]}/a2a"
            card = diagnosis_card(url, "JSONRPC")
            app = diagnosis_app(
                card,
                "/a2a",
                executor=business,
                task_store=store,
                plugins=sequential(plugin),
            )
            async with (
                serve(app, sock),
                httpx.AsyncClient(
                    headers={"Authorization": "Bearer test-client-a"},
                    trust_env=False,
                    timeout=20,
                ) as http,
            ):
                yield (
                    url,
                    ClientFactory(
                        ClientConfig(httpx_client=http, streaming=False)
                    ).create(card),
                    plugin,
                )
    finally:
        await engine.dispose()


def message(text, task=None):
    msg = pb.Message(
        message_id=str(uuid4()), role=pb.ROLE_USER, parts=[pb.Part(text=text)]
    )
    if task:
        msg.task_id = task.id
        msg.context_id = task.context_id
    return pb.SendMessageRequest(message=msg)


async def send(client, req):
    events = [e async for e in client.send_message(req)]
    assert len(events) == 1 and events[0].HasField("task")
    return events[0].task


async def expect(client, req, kind, text):
    try:
        await send(client, req)
    except kind as exc:
        assert text in str(exc), exc
    else:
        raise AssertionError("Unexpected acceptance")


async def main(root):
    assert importlib.util.find_spec("agentanycast") is None
    original = root / "original"
    original.mkdir()
    app = Business()
    async with AsyncExitStack() as stack:
        url, first, _ = await stack.enter_async_context(service(original, app))
        _, second, _ = await stack.enter_async_context(service(original, app))
        report = await probe(
            url, "test-client-a", isolated=True, release="owner-only", retention=300
        )
        assert all(
            report["checks"][k]["status"] == "observed"
            for k in ("list", "submit", "freshRead", "replay")
        ), report
        assert app.accepted == 1
        waiting = await send(first, message("diagnose"))
        answer = message("isolated runner", waiting)
        running = asyncio.create_task(send(first, answer))
        await asyncio.wait_for(app.started.wait(), 10)
        try:
            await expect(second, answer, InternalError, "unknown")
        finally:
            app.release.set()
        done = await running
        assert done.status.state == pb.TASK_STATE_COMPLETED and done.id == waiting.id
        assert (await send(second, answer)).id == done.id
        conflict = pb.SendMessageRequest()
        conflict.CopyFrom(answer)
        conflict.message.parts[0].text = "decline"
        await expect(second, conflict, InvalidParamsError, "different intent")
        assert (app.accepted, app.actions) == (3, 1)
    restored = root / "backup"
    shutil.copytree(original, restored)
    shutil.rmtree(original)
    fresh = Business()
    async with service(restored, fresh) as (_, client, plugin):
        replay = await send(client, answer)
        assert (replay.id, replay.context_id, replay.artifacts) == (
            done.id,
            done.context_id,
            done.artifacts,
        )
        fresh.denied = True
        await expect(client, answer, InvalidParamsError, "denied")
        fresh.denied = False
        # Simulate elapsed retention only in the disposable, restored copy.
        with closing(sqlite3.connect(restored / "receipts.db")) as db, db:
            db.execute("UPDATE a2a_receipts SET retry_until=0")
        assert plugin.expire() == 3
        await expect(client, answer, InvalidParamsError, "expired")
        assert (fresh.accepted, fresh.actions) == (0, 0)
    print(
        json.dumps(
            {
                "probe": report,
                "dispatches": app.accepted,
                "actions": app.actions,
                "afterRestore": fresh.actions,
                "concurrent": "unknown",
                "conflict": "denied",
                "revokedReplay": "denied",
                "expired": "denied",
            }
        )
    )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Enable assertions")
    with TemporaryDirectory() as folder:
        asyncio.run(main(Path(folder)))
