"""Exercise the installed CLI across process restarts and credential changes."""

import argparse
import asyncio
import hashlib
import json
import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from ambiguous_submission import RecordedDiagnosis
from private_http import daemon, export, import_route, relay, serve, unused_port
from standard_protocols import EVIDENCE, QUESTION, diagnosis_app, diagnosis_card
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, Response
from starlette.routing import Route


class CancelRace(BaseHTTPMiddleware):
    """Let a second CLI finish the task between the first CLI's read and cancel."""

    def __init__(self, app):
        super().__init__(app)
        self.arrived = asyncio.Event()
        self.resume = asyncio.Event()
        self.requests = 0

    async def dispatch(self, request, call_next):
        if request.method == "POST" and (await request.json()).get("method") == "CancelTask":
            self.requests += 1
            if self.requests == 1:
                self.arrived.set()
                await self.resume.wait()
        return await call_next(request)


async def probe(node, home, circuit, previous=None):
    port = unused_port()
    url = f"http://127.0.0.1:{port}/a2a"
    executor = RecordedDiagnosis()
    evidence = home / "original"
    evidence.write_bytes(EVIDENCE.encode())
    executor.file_result = (
        url.removesuffix("/a2a") + "/artifact",
        {
            "size": evidence.stat().st_size,
            "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
        },
    )

    async def download(request):
        if request.headers.get("authorization") != "Bearer test-client-a-rotated":
            return Response(status_code=403)
        return FileResponse(evidence)

    app = CancelRace(
        diagnosis_app(
            diagnosis_card(url, "JSONRPC"),
            "/rpc",
            executor=executor,
            extra_routes=[Route("/file", download)],
        )
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        async with serve(app, listener) as upstream:
            async with daemon(node, home / "caller", direct=False) as (caller, _):
                pass
            async with daemon(
                node,
                home / "owner",
                export("/a2a", upstream + "/rpc", caller)
                + export("/artifact", upstream + "/file", caller),
                direct=not circuit,
                relay_address=circuit,
                relay_enabled=bool(circuit),
            ) as (owner, direct):
                peer = f"{circuit}/p2p-circuit/p2p/{owner}" if circuit else direct
                async with daemon(
                    node,
                    home / "caller",
                    import_route("/a2a", port, peer) + import_route("/artifact", port, peer),
                    direct=False,
                    relay_enabled=bool(circuit),
                ):
                    await exercise(home, owner, url, app, previous)
    # Both peers and the upstream have stopped. Recover IDs with no endpoint or token.
    proc = await asyncio.create_subprocess_exec(
        str(Path(sys.executable).with_name("agentanycast")),
        "task",
        "history",
        "--service",
        owner + "/a2a",
        "--subject",
        "client-a",
        "--journal",
        str(home / "journal.sqlite"),
        env={k: v for k, v in os.environ.items() if not k.startswith("AGENTANYCAST_")},
        stdout=asyncio.subprocess.PIPE,
    )
    output, _ = await proc.communicate()
    assert proc.returncode == 0
    info = json.loads(output)
    assert info["localOnly"] and info["nextBefore"] is None
    calls = info["calls"]
    assert [c["messageId"] for c in calls] == [
        "to-cancel",
        "decline",
        "second",
        "answer",
        "request",
    ]
    assert all(c["acknowledgement"] == "task" and c["taskId"] for c in calls)
    assert calls[-1]["taskId"] == calls[-2]["taskId"]
    assert app.requests == 2, app.requests
    assert [message for message, _ in executor.executions] == [
        "request",
        "answer",
        "second",
        "decline",
        "to-cancel",
    ], executor.executions
    print(
        json.dumps(
            {
                "path": "relay" if circuit else "direct",
                "executions": len(executor.executions),
                "status": "passed",
                "previousCli": bool(previous),
                "offlineCalls": len(calls),
            }
        )
    )


async def exercise(home, owner, url, race, previous):
    async def run(*args, token="test-client-a", error=False, data=None, binary=None):
        process = await asyncio.create_subprocess_exec(
            str(binary or Path(sys.executable).with_name("agentanycast")),
            "task",
            *args,
            env=dict(
                os.environ,
                AGENTANYCAST_A2A_URL=url,
                AGENTANYCAST_ARTIFACT_URL=url.removesuffix("/a2a") + "/artifact",
                AGENTANYCAST_ARTIFACT_TOKEN="test-client-a-rotated",
                AGENTANYCAST_A2A_TOKEN=token,
                AGENTANYCAST_A2A_SERVICE=owner + "/a2a",
                AGENTANYCAST_A2A_SUBJECT="client-a",
                AGENTANYCAST_A2A_JOURNAL=str(home / "journal.sqlite"),
            ),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        output, errors = await process.communicate(data)
        assert process.returncode == int(error), (output, errors)
        return json.loads(output)

    first = await run("submit", "request", "--text", "Run the diagnostic.", binary=previous)
    task = first["task"]
    assert task["status"]["message"]["parts"][0]["text"] == QUESTION
    again = await run("submit", "request", "--text", "Run the diagnostic.")
    assert again["task"]["id"] == task["id"]
    pending = await run("pending", token="test-client-a-rotated")
    assert pending["pending"][0]["replyTo"] == "request"
    assert pending["pending"][0]["task"]["id"] == task["id"]
    denied = await run("show", "request", token="invalid", error=True)
    assert denied["httpStatus"] == 401
    late_cancel = asyncio.create_task(run("cancel", "request", error=True))
    try:
        await asyncio.wait_for(race.arrived.wait(), 30)
        complete = await run(
            "answer",
            "answer",
            "--reply-to",
            "request",
            "--text",
            "-",
            data=b"isolated runner",
            token="test-client-a-rotated",
        )
    finally:
        race.resume.set()
        outcome = await late_cancel
    assert outcome["task"]["status"]["state"] == "TASK_STATE_COMPLETED", outcome
    assert outcome["cancellation"] == "not_canceled"
    assert outcome["task"]["artifacts"][0]["parts"][0]["text"] == EVIDENCE
    assert complete["task"]["id"] == task["id"]
    duplicate = await run("answer", "answer", "--reply-to", "request", "--text", "isolated runner")
    assert duplicate["task"]["id"] == task["id"]
    recovered = await run("show", "request")
    assert recovered["task"]["artifacts"][0]["parts"][0]["text"] == EVIDENCE
    item = next(a for a in recovered["task"]["artifacts"] if a["name"] == "file")
    output = home / "download"
    options = (
        "fetch",
        "request",
        "--artifact-id",
        item["artifactId"],
        "--output",
        str(output),
        "--max-bytes",
        str(len(EVIDENCE.encode())),
    )
    fetched = await run(*options)
    assert fetched["taskId"] == task["id"] and output.read_bytes() == EVIDENCE.encode()
    assert "already exists" in (await run(*options, error=True))["error"]
    if previous:
        restored = await run("show", "request", binary=previous)
        assert restored["task"] == recovered["task"]
        adopted = await run("show", "answer", binary=previous)
        assert adopted["task"]["id"] == task["id"]
        print(json.dumps({"restoredTask": task["id"], "fileDigest": fetched["sha256"]}))
    assert (await run("pending"))["pending"] == []
    await run("submit", "second", "--text", "Run the diagnostic.")
    rejected = await run("answer", "decline", "--reply-to", "second", "--text", "decline")
    assert rejected["task"]["status"]["state"] == "TASK_STATE_REJECTED"
    waiting = await run("submit", "to-cancel", "--text", "Run the diagnostic.")
    denied = await run("cancel", "to-cancel", token="test-client-b", error=True)
    assert "task" not in denied
    canceled = await run("cancel", "to-cancel", token="test-client-a-rotated")
    assert canceled["cancellation"] == "confirmed"
    assert canceled["task"]["id"] == waiting["task"]["id"]
    assert (await run("cancel", "to-cancel"))["cancellation"] == "confirmed"
    final = await run("show", "to-cancel")
    assert final["task"]["status"]["state"] == "TASK_STATE_CANCELED"
    assert not (await run("pending"))["pending"]


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("--relay", type=Path)
    parser.add_argument("--previous-cli", type=Path, help="Previous CLI for submit and rollback")
    args = parser.parse_args()
    if args.previous_cli and os.environ.get("PYTHONPATH"):
        parser.error("Unset PYTHONPATH so each CLI uses its own installation.")
    with TemporaryDirectory(dir="/tmp", prefix="aa-cli-") as folder:
        home = Path(folder)
        # This exercises a fresh interpreter for each command. Cross-architecture
        # containers can spend several seconds importing the SDK per invocation.
        async with asyncio.timeout(180), relay(args.relay, home) as circuit:
            await probe(args.node, home, circuit, args.previous_cli)


if __name__ == "__main__":
    asyncio.run(main())
