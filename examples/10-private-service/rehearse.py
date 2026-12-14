"""Run an isolated, local two-party MCP exercise from an extracted field kit."""

import argparse
import asyncio
import hashlib
import json
import socket
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
BUNDLE = ROOT / "preview"
sys.path.insert(0, str(BUNDLE))
from pairing import pair
from private_http import relay, serve, unused_port
from release_check import check, expect_denied, service


@asynccontextmanager
async def peer(directory, reserve=False):
    log = directory / "logs"
    with log.open("w") as out:
        process = await asyncio.create_subprocess_exec(
            str(BUNDLE / "bin/agentanycastd"),
            "-config",
            str(directory / "node.toml"),
            stdout=asyncio.subprocess.PIPE,
            stderr=out,
        )
        try:
            async with asyncio.timeout(30):
                key, _, identity = (await process.stdout.readline()).decode().strip().partition("=")
                if key != "PEER_ID" or not identity:
                    raise RuntimeError("Peer startup failed")
                if reserve:
                    while '"msg":"relay reserved"' not in log.read_text():
                        if process.returncode is not None:
                            raise RuntimeError("Relay reservation failed")
                        await asyncio.sleep(0.05)
            yield identity
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except TimeoutError:
                    process.kill()
                    await process.wait()


async def prepare(*args):
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        str(BUNDLE / "prepare.py"),
        *map(str, args),
        stdout=asyncio.subprocess.DEVNULL,
    )
    if await proc.wait():
        raise RuntimeError("Cannot prepare peer")


async def exercise(home, via_relay, expected):
    node = BUNDLE / "bin/agentanycastd"
    owner = home / "owner"
    caller = home / "caller"
    async with AsyncExitStack() as stack:
        sock = stack.enter_context(socket.socket())
        sock.bind(("127.0.0.1", 0))
        upstream = await stack.enter_async_context(serve(service(BUNDLE, expected), sock))
        circuit = await stack.enter_async_context(
            relay(BUNDLE / "bin/agentanycast-relay" if via_relay else None, home)
        )
        listen = f"/ip4/127.0.0.1/tcp/{unused_port()}"
        transport = ["--relay", circuit] if circuit else ["--listen", listen]
        await prepare("owner", owner, "--path", "/mcp", "--upstream", upstream + "/mcp", *transport)
        identity = await stack.enter_async_context(peer(owner, via_relay))
        port = unused_port()
        await prepare(
            "caller",
            caller,
            "--path",
            "/mcp",
            "--port",
            port,
            "--owner",
            identity if circuit else listen + "/p2p/" + identity,
            *(transport if circuit else []),
        )
        remote = await stack.enter_async_context(peer(caller))
        options = ("-peer", remote, "-path", "/mcp")
        await expect_denied(port)
        await pair(node, owner, "allow", *options, "-ttl", "3m")
        try:
            await check(port, expected)
        finally:
            await pair(node, owner, "revoke", *options)
        await expect_denied(port)
        connections = [
            event["addr"]
            for line in (caller / "logs").read_text().splitlines()
            if (event := json.loads(line)).get("msg") == "peer connected"
            and event["peer"] == identity
        ]
        assert connections and all(("/p2p-circuit" in addr) == via_relay for addr in connections)


async def run(via_relay):
    expected = hashlib.sha256((BUNDLE / "SHA256SUMS").read_bytes()).hexdigest()
    with TemporaryDirectory(prefix="aa-field-", dir="/tmp") as folder:
        async with asyncio.timeout(150):
            await exercise(Path(folder), via_relay, expected)
    assert not Path(folder).exists()
    print(json.dumps({"localOnly": True, "relay": via_relay, "cleaned": True, "passed": True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--relay", action="store_true")
    args = parser.parse_args()
    if not __debug__ or not sys.dont_write_bytecode:
        parser.error("Run with python -B and assertions enabled to keep the preview immutable")
    asyncio.run(run(args.relay))
