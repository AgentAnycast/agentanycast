"""Run the paired release check using the new owner with a previous and new caller."""

import argparse
import asyncio
import json
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from pairing import pair
from private_http import relay, serve, unused_port

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/10-private-service"
sys.path.insert(0, str(EXAMPLE))
from release_check import check, service  # noqa: E402


async def prepare(bundle, *args, fails=False):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        str(bundle / "prepare.py"),
        *map(str, args),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == (2 if fails else 0), (stdout, stderr)


@asynccontextmanager
async def start(node, directory, *, reserve=False, unsupported=False):
    log = directory / "logs"
    with log.open("w") as output:
        child = await asyncio.create_subprocess_exec(
            str(node),
            "-config",
            str(directory / "node.toml"),
            stdout=asyncio.subprocess.PIPE,
            stderr=output,
        )
        try:
            async with asyncio.timeout(15):
                if unsupported:
                    assert await child.wait() == 1
                    assert "requires at least one allowed peer" in log.read_text()
                    identity = None
                else:
                    identity = (await child.stdout.readline()).decode().strip()
                    assert identity.startswith("PEER_ID="), log.read_text()
                    identity = identity.split("=", 1)[1]
                    if reserve:
                        while '"msg":"relay reserved"' not in log.read_text():
                            assert child.returncode is None, log.read_text()
                            await asyncio.sleep(0.05)
            yield identity
        finally:
            if child.returncode is None:
                child.terminate()
                try:
                    await asyncio.wait_for(child.wait(), 5)
                except TimeoutError:
                    child.kill()
                    await child.wait()


async def exercise(bundle, previous, expected, circuit, home, upstream):
    old = previous / "bin/agentanycastd"
    new = bundle / "bin/agentanycastd"
    owner_dir, caller_dir = home / "owner", home / "caller"
    listen = f"/ip4/127.0.0.1/tcp/{unused_port()}"
    transport = ["--relay", circuit] if circuit else ["--listen", listen]
    owner_args = ["owner", owner_dir, "--path", "/mcp", "--upstream", upstream, *transport]
    await prepare(bundle, *owner_args)
    await prepare(bundle, *owner_args, fails=True)
    async with start(old, owner_dir, unsupported=True):
        pass
    existing = await pair(new, owner_dir, "identity")
    async with start(new, owner_dir, reserve=bool(circuit)) as owner:
        assert existing["peer"] == owner
        port = unused_port()
        await prepare(
            bundle,
            "caller",
            caller_dir,
            "--path",
            "/mcp",
            "--port",
            port,
            "--owner",
            owner if circuit else listen + "/p2p/" + owner,
            *(transport if circuit else []),
        )
        endpoint = f"http://127.0.0.1:{port}/mcp"
        async with httpx.AsyncClient(trust_env=False, timeout=12) as http:
            async with start(old, caller_dir) as caller:
                options = ["-peer", caller, "-path", "/mcp"]
                assert (await http.post(endpoint)).status_code == 403
                await pair(new, owner_dir, "allow", *options, "-ttl", "10m")
                await check(port, expected)
            async with start(new, caller_dir) as upgraded:
                assert upgraded == caller
                await check(port, expected)
                await pair(new, owner_dir, "revoke", *options)
                assert (await http.post(endpoint)).status_code == 403
        print(
            json.dumps(
                {
                    "oldOwner": "refused",
                    "callerIdentityRetained": True,
                    "path": "relay" if circuit else "direct",
                    "revoked": True,
                }
            )
        )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("previous", type=Path)
    parser.add_argument("expected")
    args = parser.parse_args()
    for binary in (None, args.bundle / "bin/agentanycast-relay"):
        with TemporaryDirectory(dir="/tmp", prefix="aa-up-") as folder, socket.socket() as sock:
            home = Path(folder)
            sock.bind(("127.0.0.1", 0))
            app = service(args.bundle, args.expected)
            async with (
                asyncio.timeout(75),
                relay(binary, home) as circuit,
                serve(app, sock) as upstream,
            ):
                await exercise(
                    args.bundle, args.previous, args.expected, circuit, home, upstream + "/mcp"
                )


if __name__ == "__main__":
    asyncio.run(main())
