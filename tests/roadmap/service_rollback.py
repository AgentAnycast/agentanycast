"""Exercise a cold A2A dependency rollback without restoring stale task data."""

import argparse
import asyncio
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from a2a.types import a2a_pb2 as pb
from a2a.utils.errors import TaskNotFoundError
from private_http import daemon, unused_port
from service_migration import (
    AUTHORIZED,
    DIGEST,
    PAYLOAD,
    client,
    collaboration,
    verify_migrated_result,
)
from standard_protocols import QUESTION, get_waiting_task, send


async def check_tasks(a2a, http, tasks, origin, results):
    results.mkdir()
    waiting = None
    for task in tasks:
        query = pb.GetTaskRequest(id=task.id)
        http.headers["Authorization"] = "Bearer test-client-b"
        try:
            await a2a.get_task(query)
        except TaskNotFoundError:
            pass
        else:
            raise AssertionError("Another subject could read the task")
        http.headers["Authorization"] = "Bearer test-client-a-rotated"
        current = await a2a.get_task(query)
        assert (current.id, current.context_id) == (task.id, task.context_id)
        assert current.status.state == task.status.state
        if current.status.state == pb.TASK_STATE_INPUT_REQUIRED:
            assert waiting is None
            waiting = current
            assert current.status.message.parts[0].text == QUESTION
        else:
            assert current.artifacts == task.artifacts
            await verify_migrated_result(http, origin, current, results / task.id)
    return waiting


async def probe(node, relay, old_python, home):
    owner = home / "owner"
    owner.mkdir()
    (owner / "artifact").write_bytes(PAYLOAD)
    caller = home / "caller"
    async with daemon(node, caller, direct=False) as (caller_id, _):
        pass
    port, artifact_port = unused_port(), unused_port()
    origin = f"http://127.0.0.1:{artifact_port}"
    db = owner / "tasks.sqlite"
    identity = None
    database = None
    pending = None
    completed = []
    expected = []
    stages = []
    # Each writer inherits unfinished work and creates new work for the next.
    # The final reader must observe all three generations without executing.
    for step, sdk in enumerate(("1.4.0", "1.4.1", "1.4.0", "1.4.1")):
        async with (
            collaboration(
                node,
                relay,
                owner,
                home / f"relay-{step}",
                caller,
                caller_id,
                port,
                artifact_port,
                python=old_python if sdk == "1.4.0" else None,
            ) as (peer, _, _),
            httpx.AsyncClient(headers=AUTHORIZED, timeout=15, trust_env=False) as http,
        ):
            assert (owner / "sdk.version").read_text() == sdk, f"Expected a2a-sdk {sdk}"
            if step == 0:
                identity = peer
                database = db.stat()
            assert peer == identity and os.path.samestat(database, db.stat())
            a2a = client(http, port)
            previous = completed + ([pending] if pending else [])
            pending = await check_tasks(a2a, http, previous, origin, home / f"read-{step}")
            if step < 3:
                if pending is None:
                    pending = await get_waiting_task(a2a)
                    expected.append({"task": pending.id, "resumed": False})
                result = await send(a2a, "isolated runner", pending)
                assert (result.id, result.context_id) == (pending.id, pending.context_id)
                await verify_migrated_result(http, origin, result, home / f"write-{step}")
                expected.append({"task": result.id, "resumed": True})
                completed.append(result)
                pending = None
                if step < 2:
                    pending = await get_waiting_task(a2a)
                    expected.append({"task": pending.id, "resumed": False})
            stages.append(
                {
                    "sdk": sdk,
                    "reopened": len(previous),
                    "completed": [task.id for task in completed],
                    "pending": pending.id if pending else None,
                }
            )
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert [json.loads(line) for line in (owner / "calls").read_text().splitlines()] == expected
    assert len({task.id for task in completed}) == 3
    return {"owner": identity, "stages": stages, "calls": len(expected), "sha256": DIGEST}


async def main(args):
    with TemporaryDirectory(prefix="aa-back-", dir="/tmp") as tmp:
        async with asyncio.timeout(240):
            return await probe(
                args.node.resolve(), args.relay.resolve(), args.old_python, Path(tmp)
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("relay", type=Path)
    parser.add_argument("--old-python", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or os.getenv("PYTHONPATH"):
        parser.error("Enable assertions and unset PYTHONPATH")
    print(json.dumps(asyncio.run(main(args))))
