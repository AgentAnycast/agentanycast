"""Run a Linux amd64 release diagnosis through a host's installed task CLI."""

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import socket
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from build_preview import LINUX_IMAGE
from private_http import daemon, export, import_route, relay, serve, unused_port
from release_diagnosis import EVIDENCE, ReleaseDiagnosis, diagnosis_app, diagnosis_card

PUBLISHED_SHA256 = "c6fb41049f2b25b9f109b07073fd90f87a44e0e85b932c5646c37f4b2cd2df82"
PORT = 48120


async def linux_owner(caller, use_relay):
    host_ip = socket.gethostbyname(socket.gethostname())
    home = Path("/tmp")
    binaries = Path("/bundle/bin")
    node = binaries / "agentanycastd"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}/a2a"
        app = diagnosis_app(
            diagnosis_card(endpoint, "JSONRPC"),
            "/a2a",
            executor=ReleaseDiagnosis(Path("/published"), node),
        )
        async with AsyncExitStack() as running:
            await running.enter_async_context(serve(app, listener))
            circuit = None
            if use_relay:
                circuit = await running.enter_async_context(
                    relay(binaries / "agentanycast-relay", home, PORT, bind_ip=host_ip)
                )
            owner, direct = await running.enter_async_context(
                daemon(
                    node,
                    home / "owner",
                    export("/a2a", endpoint, caller),
                    direct=not use_relay,
                    direct_port=PORT,
                    bind_ip=host_ip,
                    relay_enabled=use_relay,
                    relay_address=circuit,
                )
            )
            address = f"{circuit}/p2p-circuit/p2p/{owner}" if circuit else direct
            print("READY=" + address, flush=True)
            await asyncio.to_thread(sys.stdin.readline)


async def diagnose(home, owner, port):
    async def call(*args):
        process = await asyncio.create_subprocess_exec(
            str(Path(sys.executable).with_name("agentanycast")),
            "task",
            *args,
            env=dict(
                os.environ,
                AGENTANYCAST_A2A_URL=f"http://127.0.0.1:{port}/a2a",
                AGENTANYCAST_A2A_TOKEN="test-client-a",
                AGENTANYCAST_A2A_SERVICE=owner + "/a2a",
                AGENTANYCAST_A2A_SUBJECT="client-a",
                AGENTANYCAST_A2A_JOURNAL=str(home / "journal.sqlite"),
            ),
            stdout=asyncio.subprocess.PIPE,
        )
        stdout, _ = await process.communicate()
        if process.returncode:
            raise RuntimeError(stdout.decode())
        return json.loads(stdout)

    first = await call("submit", "check", "--text", "Run the diagnostic.")
    waiting = first["task"]
    assert waiting["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    assert (await call("pending"))["pending"][0]["replyTo"] == "check"
    answer = await call("answer", "runner", "--reply-to", "check", "--text", "isolated runner")
    task = (await call("show", "check"))["task"]
    assert task["id"] == answer["task"]["id"] == waiting["id"]
    assert task["contextId"] == waiting["contextId"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED", task["status"]
    report = json.loads(task["artifacts"][0]["parts"][0]["text"])
    assert report["host"] == "Linux x86_64"
    for name in ("candidateWorking", "candidateDirectCompletion"):
        assert report[name]["status"] == "completed" and report[name]["artifacts"] == [EVIDENCE]
    return dict(report, a2aTask=task["id"])


async def test_host(node, bundle, published, use_relay, home):
    with published.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != PUBLISHED_SHA256:
            raise ValueError("Expected the Linux amd64 v0.7.2 release")
    old = home / "published"
    shutil.copyfile(published, old)
    old.chmod(0o755)
    caller_home = home / "caller"
    async with daemon(node, caller_home, direct=False) as (caller, _):
        pass
    port, local = unused_port(), unused_port()
    name = "aa-diagnosis-" + uuid4().hex[:12]
    container = await asyncio.create_subprocess_exec(
        "docker",
        "run",
        "--rm",
        "-i",
        "--name",
        name,
        "--platform",
        "linux/amd64",
        "--cap-drop=ALL",
        "-p",
        f"127.0.0.1:{port}:{PORT}",
        "-v",
        f"{bundle}:/bundle:ro",
        "-v",
        f"{old}:/published:ro",
        "-v",
        f"{Path(__file__).resolve().parent}:/probe:ro",
        LINUX_IMAGE,
        "sh",
        "-ec",
        "python -m pip install -q --disable-pip-version-check --no-index --no-cache-dir "
        "--no-compile "
        "--require-hashes --find-links /bundle/wheels -r /bundle/requirements.txt >&2\n"
        'exec python -B /probe/cross_platform.py owner "$@"',
        "run",
        caller,
        *(["--relay"] if use_relay else []),
        stdout=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(180):
            while line := await container.stdout.readline():
                if line.startswith(b"READY="):
                    remote = line.decode().strip().removeprefix("READY=")
                    break
            else:
                raise RuntimeError("Linux owner failed to start")
            suffix = remote.split(f"/tcp/{PORT}/p2p/")[1]
            owner = suffix.split("/")[-1]
            peer = f"/ip4/127.0.0.1/tcp/{port}/p2p/{suffix}"
            async with daemon(
                node,
                caller_home,
                import_route("/a2a", local, peer),
                direct=False,
                relay_enabled=use_relay,
            ):
                report = await diagnose(home, owner, local)
                connections = [
                    entry["addr"]
                    for line in (caller_home / "logs").read_text().splitlines()
                    if (entry := json.loads(line)).get("msg") == "peer connected"
                    and entry["peer"] == owner
                ]
                assert connections and all(
                    ("/p2p-circuit" in address) == use_relay for address in connections
                )
                print(json.dumps(dict(report, path="relay" if use_relay else "direct")))
    finally:
        container.stdin.close()
        try:
            await asyncio.wait_for(container.wait(), 15)
        except TimeoutError:
            stop = await asyncio.create_subprocess_exec("docker", "stop", "-t", "3", name)
            await stop.wait()
            await container.wait()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    host = commands.add_parser("verify")
    host.add_argument("node", type=Path)
    host.add_argument("bundle", type=Path)
    host.add_argument("published", type=Path)
    commands.add_parser("owner").add_argument("caller")
    for command in commands.choices.values():
        command.add_argument("--relay", action="store_true")
    args = parser.parse_args()
    if args.mode == "owner":
        await linux_owner(args.caller, args.relay)
    else:
        with TemporaryDirectory(dir=Path.home(), prefix=".aa-cross-") as home:
            await test_host(
                args.node.resolve(), args.bundle.resolve(), args.published, args.relay, Path(home)
            )


if __name__ == "__main__":
    asyncio.run(main())
