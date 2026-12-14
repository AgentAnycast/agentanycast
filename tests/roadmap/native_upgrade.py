"""Check native task and identity continuity across a partial daemon upgrade."""

import argparse
import asyncio
import json
import shutil
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from agentanycast import Part
from agentanycast._generated.agentanycast.v1 import a2a_models_pb2 as pb
from agentanycast.task import Artifact
from native_result import EVIDENCE, local_node


async def connect(caller, owner):
    info = await owner._grpc.get_node_info()
    await caller.connect_peer(owner.peer_id, list(info.listen_addresses))
    return list(info.listen_addresses)


async def get_task(node, task_id, state):
    async with asyncio.timeout(5):
        while True:
            task = await node._grpc.get_task(task_id)
            if task.status == state:
                return task
            await asyncio.sleep(0.03)


def artifacts(task):
    return [
        part.text_part.text for artifact in task.artifacts for part in artifact.parts
    ]


def assert_same_task(task, initial):
    assert task.task_id == initial.task_id
    assert task.context_id == initial.context_id
    assert task.originator_peer_id == initial.originator_peer_id
    assert task.created_at == initial.created_at


@asynccontextmanager
async def worker(owner, *, completes):
    handled = asyncio.Queue()

    @owner.on_task
    async def diagnose(task):
        await task.update_status("working")
        if completes:
            await task.complete(
                [Artifact(name="diagnosis", parts=[Part(text=EVIDENCE)])]
            )
        handled.put_nowait(task.task_id)

    serving = asyncio.create_task(owner.serve_forever())
    try:
        yield handled
    finally:
        serving.cancel()
        with suppress(asyncio.CancelledError):
            await serving


async def submit(caller, owner, handled):
    handle = await caller.send_task(
        {"parts": [{"type": "text", "text": "Run the diagnostic."}]},
        peer_id=owner.peer_id,
    )
    assert await asyncio.wait_for(handled.get(), timeout=5) == handle.task_id
    return handle


def backup_closed_node(source, backup):
    backup.mkdir(mode=0o700)
    shutil.copy2(source / "key", backup / "key")
    shutil.copy2(source / "node.toml", backup / "node.toml")
    shutil.copytree(source / "store", backup / "store")


async def verify_caller_upgrade(published, candidate, home):
    home.mkdir()
    async with local_node(published, home / "owner", "owner") as owner:
        async with local_node(published, home / "caller", "caller") as caller:
            caller_id = caller.peer_id
            await connect(caller, owner)
        async with local_node(candidate, home / "caller", "caller") as caller:
            assert caller.peer_id == caller_id
            await connect(caller, owner)
            async with worker(owner, completes=True) as handled:
                mixed = await submit(caller, owner, handled)
            done = await get_task(caller, mixed.task_id, pb.TASK_STATUS_COMPLETED)
            assert artifacts(done) == [EVIDENCE]
            return done.task_id


async def probe(published, candidate, home):
    async with AsyncExitStack() as legacy_owner:
        owner = await legacy_owner.enter_async_context(
            local_node(published, home / "owner", "owner")
        )
        owner_id = owner.peer_id
        async with local_node(published, home / "caller", "caller") as caller:
            caller_id = caller.peer_id
            await connect(caller, owner)
            async with worker(owner, completes=False) as handled:
                initial_handle = await submit(caller, owner, handled)
            initial = await get_task(
                owner, initial_handle.task_id, pb.TASK_STATUS_WORKING
            )
            await get_task(caller, initial.task_id, pb.TASK_STATUS_WORKING)
            await legacy_owner.aclose()

            async with local_node(candidate, home / "owner", "owner") as owner:
                assert owner.peer_id == owner_id
                address_before_restore = await connect(caller, owner)
                recovered = await get_task(
                    owner, initial.task_id, pb.TASK_STATUS_WORKING
                )
                assert_same_task(recovered, initial)
                # The test operator still has the job result. Recover its
                # original task record and finish it through the worker RPC.
                await owner._grpc.complete_task(
                    initial.task_id,
                    [
                        pb.Artifact(
                            parts=[pb.Part(text_part=pb.TextPart(text=EVIDENCE))]
                        )
                    ],
                )
                original_completed = await get_task(
                    owner, initial.task_id, pb.TASK_STATUS_COMPLETED
                )
                assert artifacts(original_completed) == [EVIDENCE]
                legacy_copy = await get_task(
                    caller, initial.task_id, pb.TASK_STATUS_COMPLETED
                )
                async with worker(owner, completes=True) as handled:
                    mixed = await submit(caller, owner, handled)
                await get_task(caller, mixed.task_id, pb.TASK_STATUS_COMPLETED)
                assert artifacts(
                    await get_task(owner, mixed.task_id, pb.TASK_STATUS_COMPLETED)
                ) == [EVIDENCE]

    backup_closed_node(home / "owner", home / "backup")
    shutil.copytree(home / "backup", home / "restored")
    # Move the original state out of the service path. Only the restored
    # directory is opened during the rest of the exercise.
    (home / "owner").rename(home / "retired")
    async with local_node(candidate, home / "caller", "caller") as caller:
        assert caller.peer_id == caller_id
        caller_record = await get_task(
            caller, initial.task_id, pb.TASK_STATUS_COMPLETED
        )
        assert caller_record.context_id == legacy_copy.context_id
        assert artifacts(caller_record) == artifacts(legacy_copy)
        async with local_node(candidate, home / "restored", "owner") as owner:
            assert owner.peer_id == owner_id
            restored = await get_task(owner, initial.task_id, pb.TASK_STATUS_COMPLETED)
            assert_same_task(restored, initial)
            assert artifacts(restored) == [EVIDENCE]
            restored_addresses = await connect(caller, owner)
            assert restored_addresses != address_before_restore
            async with worker(owner, completes=True) as handled:
                latest = await submit(caller, owner, handled)
            latest_task = await latest.wait(timeout=5)
            assert [
                part.text
                for artifact in latest_task.artifacts
                for part in artifact.parts
            ] == [EVIDENCE]

    caller_only = await verify_caller_upgrade(
        published, candidate, home / "caller-only"
    )
    return {
        "sdk": version("agentanycast"),
        "ownerPeerStable": owner_id,
        "callerPeerStable": caller_id,
        "taskRecovered": initial.task_id,
        "workingTaskCompletedAfterPartialUpgrade": True,
        "legacyCallerPersistedArtifacts": len(legacy_copy.artifacts),
        "resultRecoveredFromBackup": True,
        "newCallOnRestoredAddress": latest.task_id,
        "resultWithOnlyCallerUpgraded": caller_only,
    }


async def main(published, candidate):
    with TemporaryDirectory(prefix="aa-upgrade-", dir="/tmp") as tmp:
        async with asyncio.timeout(40):
            return await probe(published, candidate, Path(tmp))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("published", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(main(args.published.resolve(), args.candidate.resolve()))
        )
    )
