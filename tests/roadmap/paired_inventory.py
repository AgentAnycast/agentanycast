"""Audit a read-only Linux staging directory from a separately paired host."""

import argparse
import asyncio
import json
import socket
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from build_preview import LINUX_IMAGE
from pair_upgrade import EXAMPLE, check, prepare, service, start
from pairing import pair
from private_http import daemon, import_route, relay, serve, unused_port

PORT = 48120


async def owner(caller, expected, via_relay):
    bundle = Path("/bundle")
    binary = bundle / "bin/agentanycastd"
    home = Path("/tmp")
    host = socket.gethostbyname(socket.gethostname())
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        async with AsyncExitStack() as stack:
            upstream = await stack.enter_async_context(serve(service(bundle, expected), sock))
            circuit = None
            if via_relay:
                circuit = await stack.enter_async_context(
                    relay(bundle / "bin/agentanycast-relay", home, PORT, bind_ip=host)
                )
            opts = ["--relay", circuit] if circuit else ["--listen", f"/ip4/{host}/tcp/{PORT}"]
            directory = home / "owner"
            await prepare(
                bundle, "owner", directory, "--path", "/mcp", "--upstream", upstream + "/mcp", *opts
            )
            identity = await stack.enter_async_context(start(binary, directory, reserve=via_relay))
            print(json.dumps({"owner": identity, "relay": circuit}), flush=True)
            for command in ("allow", "revoke"):
                if (await asyncio.to_thread(sys.stdin.readline)).strip() != command:
                    return
                extra = ["-ttl", "3m"] if command == "allow" else []
                policy = await pair(
                    binary, directory, command, "-peer", caller, "-path", "/mcp", *extra
                )
                print(policy["state"], flush=True)
            await asyncio.to_thread(sys.stdin.readline)


async def host(local, bundle, expected, via_relay, home):
    binary = local / "bin/agentanycastd"
    directory = home / "caller"
    async with daemon(binary, directory, direct=False) as (caller, _):
        pass
    base = Path(__file__).resolve().parents[2]
    port = unused_port()
    name = "aa-inventory-" + uuid4().hex[:12]
    container = await asyncio.create_subprocess_exec(
        "docker",
        "run",
        "--rm",
        "--pull=never",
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
        f"{base / 'tests/roadmap'}:/project/tests/roadmap:ro",
        "-v",
        f"{EXAMPLE}:/project/examples/10-private-service:ro",
        LINUX_IMAGE,
        "sh",
        "-ec",
        "python -m pip install -q --disable-pip-version-check --no-index --no-cache-dir "
        "--no-compile --require-hashes --find-links /bundle/wheels "
        "-r /bundle/requirements.txt >&2\n"
        'exec python -B /project/tests/roadmap/paired_inventory.py owner "$@"',
        "run",
        caller,
        expected,
        *(["--relay"] if via_relay else []),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )

    async def change(action, state):
        container.stdin.write((action + "\n").encode())
        await container.stdin.drain()
        assert (await container.stdout.readline()).decode().strip() == state

    try:
        async with asyncio.timeout(240):
            ready = json.loads(await container.stdout.readline())
            address = f"/ip4/127.0.0.1/tcp/{port}/p2p/"
            owner_id = ready["owner"]
            if via_relay:
                target = address + ready["relay"].split("/")[-1] + "/p2p-circuit/p2p/" + owner_id
            else:
                target = address + owner_id
            listen = unused_port()
            endpoint = f"http://127.0.0.1:{listen}/mcp"
            async with daemon(
                binary,
                directory,
                import_route("/mcp", listen, target),
                direct=False,
                relay_enabled=via_relay,
            ) as (reopened, _):
                assert reopened == caller
                async with httpx.AsyncClient(trust_env=False, timeout=15) as http:
                    assert (await http.post(endpoint)).status_code == 403
                    await change("allow", "active")
                    await check(listen, expected)
                    await change("revoke", "absent")
                    assert (await http.post(endpoint)).status_code == 403
            paths = [
                e["addr"]
                for line in (directory / "logs").read_text().splitlines()
                if (e := json.loads(line)).get("msg") == "peer connected" and e["peer"] == owner_id
            ]
            assert paths and all(("/p2p-circuit" in p) == via_relay for p in paths)
            print(
                json.dumps(
                    {
                        "owner": owner_id,
                        "path": "relay" if via_relay else "direct",
                        "before": 403,
                        "after": 403,
                    }
                )
            )
    finally:
        container.stdin.close()
        try:
            await asyncio.wait_for(container.wait(), 20)
        except TimeoutError:
            stop = await asyncio.create_subprocess_exec("docker", "stop", "-t", "3", name)
            await stop.wait()
            await container.wait()
    assert container.returncode == 0


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("owner").add_argument("caller")
    verify = modes.add_parser("verify")
    verify.add_argument("local", type=Path)
    verify.add_argument("linux", type=Path)
    for command in modes.choices.values():
        command.add_argument("expected")
        command.add_argument("--relay", action="store_true")
    args = parser.parse_args()
    if args.mode == "owner":
        await owner(args.caller, args.expected, args.relay)
    else:
        with TemporaryDirectory(dir="/tmp", prefix="aa-release-") as folder:
            await host(
                args.local.resolve(), args.linux.resolve(), args.expected, args.relay, Path(folder)
            )


if __name__ == "__main__":
    asyncio.run(main())
