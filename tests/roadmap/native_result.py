"""Check the result of a native call through two isolated daemon processes."""

import argparse
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from importlib.metadata import version
import json
from pathlib import Path
import tempfile
import time

from agentanycast import AgentCard, Node, Part
from agentanycast.task import Artifact


EVIDENCE = "diagnostic evidence: one completed invocation"


@asynccontextmanager
async def local_node(binary: Path, directory: Path, name: str):
    directory.mkdir(exist_ok=True)
    address = f"unix://{directory / 'rpc.sock'}"
    config = directory / "node.toml"
    config.write_text(
        f"key_path = {json.dumps(str(directory / 'key'))}\n"
        f"store_path = {json.dumps(str(directory / 'store'))}\n"
        'listen_addrs = ["/ip4/127.0.0.1/tcp/0"]\n'
        "bootstrap_peers = []\n"
        "enable_mdns = false\n"
        "enable_relay_client = false\n"
        "enable_hole_punching = false\n"
        "[anp]\nenabled = false\n"
    )
    with (directory / "daemon.log").open("w+") as log:
        daemon = await asyncio.create_subprocess_exec(
            str(binary), "-config", str(config), "-grpc-listen", address,
            stdout=log, stderr=log,
        )
        try:
            async with asyncio.timeout(10):
                while not (directory / "rpc.sock").exists():
                    if daemon.returncode is not None:
                        raise RuntimeError(f"daemon exited with {daemon.returncode}")
                    await asyncio.sleep(0.02)
            async with Node(card=AgentCard(name=name), daemon_addr=address) as node:
                yield node
        except Exception:
            log.seek(0)
            print(log.read())
            raise
        finally:
            if daemon.returncode is None:
                daemon.terminate()
                try:
                    await asyncio.wait_for(daemon.wait(), 5)
                except TimeoutError:
                    daemon.kill()
                    await daemon.wait()


async def probe(binary: Path, skip_working: bool):
    with tempfile.TemporaryDirectory(prefix="aa-m0-", dir="/tmp") as temporary:
        root = Path(temporary)
        async with AsyncExitStack() as stack:
            server = await stack.enter_async_context(local_node(binary, root / "s", "diagnosis"))
            caller = await stack.enter_async_context(local_node(binary, root / "c", "caller"))
            outcome = asyncio.get_running_loop().create_future()

            @server.on_task
            async def diagnose(task):
                try:
                    if not skip_working:
                        await task.update_status("working")
                        # Leave time for the caller to subscribe and receive Working.
                        # The probe isolates arrival of the completed artifact.
                        await asyncio.sleep(0.4)
                    await task.complete(
                        artifacts=[Artifact(name="diagnosis", parts=[Part(text=EVIDENCE)])]
                    )
                    outcome.set_result("accepted")
                except Exception as exc:
                    outcome.set_result(str(exc))

            async def stop_serving(serving):
                serving.cancel()
                await serving

            serving = asyncio.create_task(server.serve_forever())
            stack.push_async_callback(stop_serving, serving)
            # Use the loopback address reported by the daemon, with discovery disabled.
            info = await server._grpc.get_node_info()
            await caller.connect_peer(server.peer_id, list(info.listen_addresses))
            started = time.monotonic()
            handle = await caller.send_task(
                {"parts": [{"type": "text", "text": "Run the diagnostic."}]},
                peer_id=server.peer_id,
            )
            server_completion = await asyncio.wait_for(outcome, 5)
            artifacts = []
            if server_completion == "accepted":
                task = await handle.wait(timeout=5)
                artifacts = [part.text for artifact in task.artifacts for part in artifact.parts]
            return {
                "sdk": version("agentanycast"),
                "taskId": handle.task_id,
                "status": handle.status.value,
                "serverCompletion": server_completion,
                "artifacts": artifacts,
                "elapsedSeconds": round(time.monotonic() - started, 3),
            }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("daemon", type=Path)
    parser.add_argument("--skip-working", action="store_true")
    args = parser.parse_args()
    report = asyncio.run(probe(args.daemon.resolve(), args.skip_working))
    print(json.dumps(report))
    raise SystemExit(0 if report["serverCompletion"] == "accepted" and report["artifacts"] == [EVIDENCE] else 1)
