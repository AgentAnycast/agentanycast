"""Run the Private HTTP profile in both directions with an independent wire peer."""

import argparse
import asyncio
import json
import socket
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from private_http import daemon, export, import_route, relay, serve, unused_port
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

PATH = "/handoff"
INPUT = b"requested release evidence"
AUTHORIZATION = {"Authorization": "Bearer fixture-owner"}


async def invoke(binary, *args, data=None):
    result = await asyncio.create_subprocess_exec(
        str(binary),
        *map(str, args),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, errors = await result.communicate(data)
    if result.returncode:
        raise AssertionError(errors.decode(errors="replace"))
    return output.decode().strip()


@asynccontextmanager
async def serve_peer(binary, home, key, allowed, upstream, relay_address):
    with (home / "independent-peer.log").open("w+") as log:
        args = ["export", str(key), allowed, upstream]
        if relay_address:
            args.append(relay_address)
        process = await asyncio.create_subprocess_exec(
            str(binary), *args, stdout=asyncio.subprocess.PIPE, stderr=log
        )
        try:
            async with asyncio.timeout(12):
                address = (await process.stdout.readline()).decode().strip()
            assert address.startswith("/ip4/127.0.0.1/tcp/"), address
            assert ("/p2p-circuit" in address) == bool(relay_address)
            yield address
        except BaseException:
            log.seek(0)
            print(log.read())
            raise
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    process.kill()
                    await process.wait()


async def probe(node, peer, relay_binary, home):
    invocations = []

    async def handoff(request):
        if request.headers.get("Authorization") != AUTHORIZATION["Authorization"]:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Bearer realm="fixture"'})
        record = {
            "method": request.method,
            "version": request.query_params["version"],
            "body": (await request.body()).decode(),
        }
        invocations.append(record)
        return JSONResponse(record, status_code=201)

    first_key, stranger_key = home / "reference.key", home / "stranger.key"
    reference = await invoke(peer, "key", first_key)
    await invoke(peer, "key", stranger_key)
    expected = {"method": "POST", "version": "release candidate", "body": INPUT.decode()}
    request_path = PATH + "?version=release%20candidate"
    app = Starlette(routes=[Route("/internal", handoff, methods=["POST"])])

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        async with AsyncExitStack() as running:
            upstream = await running.enter_async_context(serve(app, listener)) + "/internal"
            circuit = await running.enter_async_context(relay(relay_binary, home))
            owner, direct = await running.enter_async_context(
                daemon(
                    node,
                    home / "node-owner",
                    export(PATH, upstream, reference),
                    direct=not circuit,
                    relay_address=circuit,
                    relay_enabled=bool(circuit),
                )
            )
            owner_address = f"{circuit}/p2p-circuit/p2p/{owner}" if circuit else direct

            async def request(key, credential, path=request_path, method="POST"):
                raw = await invoke(
                    peer, "request", key, owner_address, method, path, credential, data=INPUT
                )
                result = json.loads(raw)
                assert ("/p2p-circuit" in result["connection"]) == bool(circuit)
                return result

            received = await request(first_key, "fixture-owner")
            assert received["status"] == 201 and json.loads(received["body"]) == expected
            denied = await request(first_key, "wrong-token")
            assert denied["status"] == 401 and denied["challenge"] == 'Bearer realm="fixture"'
            assert (await request(stranger_key, "fixture-owner"))["status"] == 403
            assert (await request(first_key, "fixture-owner", path="/private"))["status"] == 403
            verb = await request(first_key, "fixture-owner", method="PUT")
            assert verb["status"] == 405 and verb["allow"] == "GET, POST, DELETE"

            async with daemon(node, home / "node-caller", direct=False) as (caller, _):
                pass
            export_address = await running.enter_async_context(
                serve_peer(peer, home, first_key, caller, upstream, circuit)
            )
            port = unused_port()
            routes = import_route(PATH, port, export_address)
            routes += import_route("/private", port, export_address)
            observed, _ = await running.enter_async_context(
                daemon(
                    node, home / "node-caller", routes, direct=False, relay_enabled=bool(circuit)
                )
            )
            assert observed == caller
            other_port = unused_port()
            await running.enter_async_context(
                daemon(
                    node,
                    home / "node-stranger",
                    import_route(PATH, other_port, export_address),
                    direct=False,
                    relay_enabled=bool(circuit),
                )
            )
            async with httpx.AsyncClient(timeout=10, trust_env=False) as http:
                caller_origin = f"http://127.0.0.1:{port}"
                endpoint = caller_origin + request_path
                result = await http.post(endpoint, content=INPUT, headers=AUTHORIZATION)
                assert result.status_code == 201 and result.json() == expected
                denied = await http.post(endpoint, content=INPUT)
                assert denied.status_code == 401 and denied.headers["WWW-Authenticate"] == (
                    'Bearer realm="fixture"'
                )
                foreign = await http.post(f"http://127.0.0.1:{other_port}{request_path}")
                assert foreign.status_code == 403
                private = await http.get(caller_origin + "/private", headers=AUTHORIZATION)
                assert private.status_code == 403
            connections = [
                entry["addr"]
                for line in (home / "node-caller" / "logs").read_text().splitlines()
                if (entry := json.loads(line)).get("msg") == "peer connected"
                and entry["peer"] == reference
            ]
            assert connections and all(
                ("/p2p-circuit" in address) == bool(circuit) for address in connections
            )
    assert invocations == [expected, expected], invocations
    print(json.dumps({
        "transport": "relay" if relay_binary else "direct",
        "independentCaller": "forwarded and authorized",
        "independentOwner": "forwarded and authorized",
        "unpairedPeers": "403 in both directions",
        "credentialChallenges": "401 in both directions",
        "externalPath": "403 in both directions",
        "applicationInvocations": len(invocations),
    }))


async def main(node, peer, relay_binary):
    with TemporaryDirectory(dir="/tmp", prefix="aa-wire-") as home:
        async with asyncio.timeout(70):
            await probe(node, peer, relay_binary, Path(home))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("peer", type=Path)
    parser.add_argument("--relay", type=Path)
    args = parser.parse_args()
    asyncio.run(main(
        args.node.resolve(), args.peer.resolve(), args.relay.resolve() if args.relay else None
    ))
