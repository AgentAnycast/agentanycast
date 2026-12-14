"""Verify independent standard clients across two AgentAnycast daemons."""

import argparse
import asyncio
import json
import socket
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import uvicorn
from a2a.client import ClientConfig, ClientFactory
from a2a.types import a2a_pb2 as pb
from standard_protocols import (
    EVIDENCE,
    check_a2a,
    check_mcp,
    diagnosis_app,
    diagnosis_card,
    finish_diagnosis,
    get_waiting_task,
    mcp_service,
)


def unused_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@asynccontextmanager
async def serve(app, listener):
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    process = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        while not server.started:
            if process.done():
                await process
                raise RuntimeError("reference HTTP service stopped before startup")
            await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        await process


@asynccontextmanager
async def serve_process(script, home, *args, startup_timeout=12, python=None):
    with (home / "service.log").open("w+") as log:
        child = await asyncio.create_subprocess_exec(
            python or sys.executable, str(script), "serve", str(home), *map(str, args),
            stdout=log, stderr=log,
        )
        try:
            async with asyncio.timeout(startup_timeout):
                while "Uvicorn running on" not in (home / "service.log").read_text():
                    if child.returncode is not None:
                        raise RuntimeError("reference A2A service exited")
                    await asyncio.sleep(0.03)
            yield child
        except BaseException:
            log.seek(0)
            print(log.read(), file=sys.stderr)
            raise
        finally:
            if child.returncode is None:
                child.terminate()
                try:
                    await asyncio.wait_for(child.wait(), timeout=5)
                except TimeoutError:
                    child.kill()
                    await child.wait()


@asynccontextmanager
async def daemon(
    binary, home, private_http="", *, relay_address=None, relay_enabled=False, direct=True,
    direct_port=0, bind_ip="127.0.0.1",
):
    home.mkdir(exist_ok=True)
    setup = home / "node.toml"
    setup.write_text(
        f"key_path = {json.dumps(str(home / 'key'))}\n"
        f"store_path = {json.dumps(str(home / 'store'))}\n"
        f"grpc_listen = {json.dumps('unix://' + str(home / 'rpc.sock'))}\n"
        f"listen_addrs = {json.dumps([f'/ip4/{bind_ip}/tcp/{direct_port}'] if direct else [])}\n"
        'bootstrap_peers = []\nenable_mdns = false\n'
        f"enable_relay_client = {json.dumps(relay_enabled)}\n"
        f"relay_reservations = {json.dumps([relay_address] if relay_address else [])}\n"
        'enable_hole_punching = false\n'
        '[anycast]\nauto_register = false\nenable_dht = false\n'
        '[anp]\nenabled = false\n'
        + private_http
    )
    with (home / "logs").open("w+") as log:
        process = await asyncio.create_subprocess_exec(
            str(binary), "-config", str(setup), stdout=asyncio.subprocess.PIPE, stderr=log
        )
        try:
            async with asyncio.timeout(10):
                started = (await process.stdout.readline()).decode().strip()
                listen = (await process.stdout.readline()).decode().strip() if direct else ""
            if not started:
                code = await asyncio.wait_for(process.wait(), 5)
                raise RuntimeError(f"{home.name} exited before reporting its identity (exit {code})")
            assert started.startswith("PEER_ID="), started
            assert not direct or listen.startswith("LISTEN_ADDR="), listen
            if relay_address:
                async with asyncio.timeout(10):
                    while '"msg":"relay reserved"' not in (home / "logs").read_text():
                        await asyncio.sleep(0.03)
            yield started.partition("=")[2], listen.partition("=")[2]
        except BaseException:
            log.seek(0)
            print(log.read())
            raise
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 4)
                except TimeoutError:
                    process.kill()
                    await process.wait()


@asynccontextmanager
async def relay(binary, home, port=0, *, bind_ip="127.0.0.1", circuit_bytes=None):
    if binary is None:
        yield None
        return
    process = await asyncio.create_subprocess_exec(
        str(binary), "-listen", f"/ip4/{bind_ip}/tcp/{port}", "-key", str(home / "relay.key"),
        *(["-circuit-bytes", str(circuit_bytes)] if circuit_bytes is not None else []),
        "-registry-listen", "127.0.0.1:0", "-api-listen=", "-metrics-listen=", "-mcp-listen=",
        stdout=asyncio.subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(8):
            while line := await process.stdout.readline():
                if line.startswith(b"RELAY_ADDR=") and b"/tcp/" in line:
                    address = line.decode().strip().partition("=")[2]
                    break
            else:
                raise RuntimeError("relay did not report its address")
        yield address
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 4)
            except TimeoutError:
                process.kill()
                await process.wait()


def export(path, upstream, peer):
    return ("\n[[private_http.exports]]\n"
            f"path = {json.dumps(path)}\nupstream = {json.dumps(upstream)}\n"
            f"allowed_peers = [{json.dumps(peer)}]\n")


def import_route(path, port, target):
    return ("\n[[private_http.imports]]\n"
            f"path = {json.dumps(path)}\nlisten = \"127.0.0.1:{port}\"\n"
            f"peer = {json.dumps(target)}\n")


async def probe(binary, home, relay_address):
    port_a2a = unused_port()
    with socket.socket() as a2a_listener, socket.socket() as mcp_listener:
        a2a_listener.bind(("127.0.0.1", 0))
        mcp_listener.bind(("127.0.0.1", 0))
        client_card = diagnosis_card(f"http://127.0.0.1:{port_a2a}/a2a", "JSONRPC")
        a2a = diagnosis_app(client_card, "/rpc")
        mcp = mcp_service().streamable_http_app(
            streamable_http_path="/api", stateless_http=True
        )
        async with serve(a2a, a2a_listener) as a2a_url, serve(mcp, mcp_listener) as mcp_url:
            async with daemon(binary, home / "caller") as (caller, _):
                pass  # Persist the caller key before configuring either owner.
            routes = export("/a2a", a2a_url + "/rpc", caller) + export("/mcp", mcp_url + "/api", caller)
            async with daemon(binary, home / "owner", routes, relay_address=relay_address,
                              relay_enabled=bool(relay_address)) as (owner, address):
                if relay_address:
                    address = f"{relay_address}/p2p-circuit/p2p/{owner}"
                result = await check_routes(
                    binary, home, client_card, caller, address, port_a2a, bool(relay_address)
                )
                connections = [
                    entry for line in (home / "caller" / "logs").read_text().splitlines()
                    if (entry := json.loads(line)).get("msg") == "peer connected"
                    and entry["peer"] == owner
                ]
                assert connections and all(
                    ("/p2p-circuit" in entry["addr"]) == bool(relay_address)
                    for entry in connections
                ), connections
            task_ids = (result["a2a"]["continuedTask"], result["waitingTask"])
            revoked = export("/a2a", a2a_url + "/rpc", owner)
            await check_after_restart(
                binary, home, client_card, owner, caller, relay_address, port_a2a, revoked
            )
            await check_after_restart(
                binary, home, client_card, owner, caller, relay_address, port_a2a, routes, task_ids
            )
            result["owner"] = owner
            result["transport"] = "circuit relay" if relay_address else "direct"
            result["revocation"] = "denied after owner config restart"
            result["recovery"] = "read result and answered original waiting task after both daemons restarted"
            print(json.dumps(result))


async def check_routes(binary, home, card, caller, address, port_a2a, relay_enabled):
    port_mcp = unused_port()
    imports = import_route("/a2a", port_a2a, address) + import_route("/mcp", port_mcp, address)
    async with daemon(binary, home / "caller", imports, relay_enabled=relay_enabled) as (restarted, _):
        assert restarted == caller
        async with httpx.AsyncClient(timeout=10) as http:
            endpoint = card.supported_interfaces[0].url
            browser = await http.post(endpoint, headers={"Origin": "https://example.invalid"})
            assert browser.status_code == 403, browser.status_code
            a2a = await check_a2a(http, card)
            client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
            waiting = await get_waiting_task(client)
        mcp = await check_mcp(f"http://127.0.0.1:{port_mcp}/mcp")
        alt_port = unused_port()
        async with daemon(binary, home / "other", import_route("/a2a", alt_port, address),
                          relay_enabled=relay_enabled), httpx.AsyncClient(timeout=10) as http:
            response = await http.post(
                f"http://127.0.0.1:{alt_port}/a2a",
                headers={"Authorization": "Bearer test-client-a"},
            )
            assert response.status_code == 403, response.status_code
        return {"a2a": a2a, "mcp": mcp, "waitingTask": waiting.id, "unpairedPeer": "denied"}


async def check_after_restart(binary, home, card, owner, caller, relay_address, port, routes,
                              task_ids=None):
    relay_enabled = bool(relay_address)
    async with daemon(binary, home / "owner", routes, relay_address=relay_address,
                      relay_enabled=relay_enabled) as (owner_restarted, address):
        assert owner_restarted == owner
        if relay_address:
            address = f"{relay_address}/p2p-circuit/p2p/{owner}"
        async with daemon(binary, home / "caller", import_route("/a2a", port, address),
                          relay_enabled=relay_enabled) as (caller_restarted, _):
            assert caller_restarted == caller
            async with httpx.AsyncClient(
                timeout=10, headers={"Authorization": "Bearer test-client-a"}
            ) as http:
                if task_ids is None:
                    response = await http.post(card.supported_interfaces[0].url)
                    assert response.status_code == 403, response.status_code
                    return
                client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
                result_id, waiting_id = task_ids
                task = await client.get_task(pb.GetTaskRequest(id=result_id))
                assert task.id == result_id and task.status.state == pb.TASK_STATE_COMPLETED
                assert task.artifacts[0].parts[0].text == EVIDENCE
                waiting = await client.get_task(pb.GetTaskRequest(id=waiting_id))
                assert waiting.id == waiting_id and waiting.status.state == pb.TASK_STATE_INPUT_REQUIRED
                await finish_diagnosis(client, waiting)


async def main(binary, relay_binary):
    async with asyncio.timeout(35):
        with TemporaryDirectory(prefix="aa-http-", dir="/tmp") as tmp:
            async with relay(relay_binary, Path(tmp)) as address:
                await probe(binary.resolve(), Path(tmp), address)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("daemon", type=Path)
    parser.add_argument("--relay", type=Path, help="exercise the self-hosted circuit relay")
    args = parser.parse_args()
    asyncio.run(main(args.daemon, args.relay.resolve() if args.relay else None))
