"""Compare a disposable unsupported service with an unmodified upstream sample."""

import argparse
import asyncio
import json
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from private_http import serve
from service_check import endpoint, probe
from upstream_a2a import UPSTREAM, server


async def review(report):
    report["observed"] -= 1000
    report["validUntil"] -= 1000
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(Path(__file__).with_name("service_check.py")),
        "--review",
        stdin=-1,
        stdout=-1,
        stderr=-1,
    )
    data, _ = await proc.communicate(json.dumps(report).encode())
    assert proc.returncode == 1 and "observed" not in [
        e["status"] for e in json.loads(data)["checks"].values()
    ]


async def main(command):
    for url, write in [
        ("https://example.org", True),
        ("http://example.org", False),
        ("http://localhost:9999", True),
        ("https://user@example.org", False),
    ]:
        try:
            endpoint(url, write)
        except ValueError:
            continue
        raise AssertionError("wrong scope")
    calls = []

    async def limited(request):
        body = await request.json()
        calls.append(body["method"])
        result = {"jsonrpc": "2.0", "id": body["id"]}
        if len(calls) == 1:
            result["error"] = {"code": -32601, "message": "private-error"}
        elif len(calls) == 2:
            result["result"] = {}
        else:
            return JSONResponse({"secret": "private-error"}, status_code=403)
        return JSONResponse(result)

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        async with serve(
            Starlette(routes=[Route("/", limited, methods=["POST"])]), s
        ) as url:
            for status in ("unsupported", "failed", "failed"):
                report = await probe(
                    url, "secret", isolated=len(calls) == 2, retention=42
                )
                assert report["checks"]["list"]["status"] == status
                assert all(
                    value["status"] == "not-run"
                    for key, value in report["checks"].items()
                    if key != "list"
                )
                assert not any(
                    v in json.dumps(report) for v in ("secret", "private-error")
                )
            assert calls == ["ListTasks"] * 3
    with TemporaryDirectory() as home:
        async with server(command, Path(home) / "log"):
            report = await probe(UPSTREAM, "", isolated=True, release="upstream-hello")
            print(json.dumps(report))
            assert all(
                report["checks"][key]["status"] == "observed"
                for key in ("list", "submit", "freshRead")
            )
            assert report["checks"]["replay"]["reason"] == "unexpected-result"
            await review(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", nargs="+")
    if not __debug__:
        raise RuntimeError("Enable assertions")
    asyncio.run(main(parser.parse_args().command))
