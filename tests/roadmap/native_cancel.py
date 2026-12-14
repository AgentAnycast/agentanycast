"""Check executor cancellation against a simultaneous native result commit."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import grpc
from agentanycast import Part, TaskCanceledError, TaskStatus
from agentanycast.task import Artifact
from native_result import EVIDENCE, local_node


async def exercise(server, caller):
    requests = asyncio.Queue()

    @server.on_task
    async def receive(task):
        await task.update_status("working")
        await requests.put(task)

    info = await server._grpc.get_node_info()
    await caller.connect_peer(server.peer_id, list(info.listen_addresses))
    observations = {}
    for order in ("complete-first", "cancel-first", "concurrent"):
        handle = await caller.send_task(
            {"parts": [{"type": "text", "text": order}]}, peer_id=server.peer_id
        )
        incoming = await asyncio.wait_for(requests.get(), 10)
        assert incoming.task_id == handle.task_id

        async def attempt(operation):
            try:
                await operation
                return True
            except grpc.aio.AioRpcError as error:
                if error.code() != grpc.StatusCode.FAILED_PRECONDITION:
                    raise
                return False

        complete = attempt(
            incoming.complete(artifacts=[Artifact(name="diagnosis", parts=[Part(text=EVIDENCE)])])
        )
        cancel = attempt(server._grpc.cancel_task(incoming.task_id))
        if order == "concurrent":
            completed, canceled = await asyncio.gather(complete, cancel)
        elif order == "complete-first":
            completed, canceled = await complete, await cancel
            assert completed
        else:
            canceled, completed = await cancel, await complete
            assert canceled
        assert completed != canceled
        try:
            result = await handle.wait(timeout=10)
            assert completed and result.status == TaskStatus.COMPLETED
            assert result.artifacts[0].parts[0].text == EVIDENCE
        except TaskCanceledError:
            assert canceled and handle.status == TaskStatus.CANCELED
        local = await server._grpc.get_task(handle.task_id)
        remote = await caller._grpc.get_task(handle.task_id)
        assert local.status == remote.status
        assert local.artifacts == remote.artifacts and len(local.artifacts) == int(completed)
        observations[order] = handle.status.value
    print(json.dumps(observations))


async def main(binary):
    with TemporaryDirectory(dir="/tmp", prefix="aa-cancel-") as directory:
        root = Path(directory)
        async with (
            local_node(binary, root / "server", "executor") as server,
            local_node(binary, root / "caller", "caller") as caller,
        ):
            serving = asyncio.create_task(server.serve_forever())
            try:
                await exercise(server, caller)
            finally:
                serving.cancel()
                await asyncio.gather(serving, return_exceptions=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    asyncio.run(main(parser.parse_args().node.resolve()))
