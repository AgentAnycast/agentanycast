"""Exercise a self-hosted relay upgrade and rollback using only a disposable key."""

import argparse
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from private_http import daemon, unused_port


@asynccontextmanager
async def launch(binary, key, port, health, budget):
    relay = await asyncio.create_subprocess_exec(
        str(binary),
        "-listen",
        f"/ip4/127.0.0.1/tcp/{port}",
        "-key",
        str(key),
        "-registry-listen",
        "127.0.0.1:0",
        "-metrics-listen",
        f"127.0.0.1:{health}",
        "-mcp-listen=",
        "-api-listen=",
        *([] if budget is None else ["-circuit-bytes", str(budget)]),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(12):
            while line := await relay.stdout.readline():
                if line.startswith(f"RELAY_ADDR=/ip4/127.0.0.1/tcp/{port}/p2p/".encode()):
                    address = line.decode().strip().split("=", 1)[1]
                    break
            else:
                raise RuntimeError(f"Relay startup failed for {binary.name}")
            async with httpx.AsyncClient(trust_env=False, timeout=2) as http:
                while True:
                    try:
                        response = await http.get(f"http://127.0.0.1:{health}/health")
                        break
                    except httpx.ConnectError:
                        await asyncio.sleep(0.1)
                response.raise_for_status()
                state = response.json()
                assert state["peer_id"] == address.split("/")[-1]
                assert state["status"] == "healthy"
        yield address
    finally:
        if relay.returncode is None:
            relay.terminate()
            try:
                await asyncio.wait_for(relay.wait(), timeout=5)
            except TimeoutError:
                relay.kill()
                await relay.wait()
                raise


async def main(node, previous, candidate):
    with TemporaryDirectory(prefix="aa-upgrade-", dir="/tmp") as folder:
        home = Path(folder)
        key = home / "relay.key"
        port, health = unused_port(), unused_port()
        assert port != health
        identities = set()
        budgets = []
        for binary, expected in [(previous, None), (candidate, 4194304), (previous, None)]:
            async with launch(binary, key, port, health, expected) as address:
                assert key.is_file() and not key.stat().st_mode & 0o077
                async with daemon(
                    node, home / "owner", direct=False, relay_enabled=True, relay_address=address
                ) as (owner, _):
                    identities.add((owner, address))
                    reservation = next(
                        event
                        for line in (home / "owner/logs").read_text().splitlines()
                        if (event := json.loads(line)).get("msg") == "relay reserved"
                    )
                    assert reservation["peer"] == address.split("/")[-1]
                    assert reservation["byte_limit"] == (expected or 131072)
                    budgets.append(reservation["byte_limit"])
        assert len(identities) == 1
        print(json.dumps({"identityPreserved": True, "byteLimits": budgets}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("node", "previous", "candidate"):
        parser.add_argument(name, type=Path)
    asyncio.run(main(**vars(parser.parse_args())))
