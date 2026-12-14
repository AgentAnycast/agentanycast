"""Use the installed CLI to obtain a scoped comparison of two owner-approved release locks."""

import argparse
import asyncio
import json
import os
import socket
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from a2a.server.tasks import DatabaseTaskStore
from a2a.types import a2a_pb2 as pb
from pair_upgrade import prepare, start
from pairing import pair
from private_http import relay, serve, unused_port
from sqlalchemy.ext.asyncio import create_async_engine
from standard_protocols import diagnosis_app

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples/11-release-knowledge"))
from release_knowledge import QUESTION, ReleaseKnowledge


@asynccontextmanager
async def application(port, home, executor):
    engine = create_async_engine(f"sqlite+aiosqlite:///{home / 'knowledge.sqlite'}")
    try:
        store = DatabaseTaskStore(engine)
        await store.initialize()
        card = pb.AgentCard(
            name="Release knowledge",
            version="1",
            description=QUESTION,
            default_input_modes=["text/plain"],
            default_output_modes=["application/json"],
            capabilities=pb.AgentCapabilities(),
            skills=[
                pb.AgentSkill(
                    id="compare",
                    name="Compare approved locks",
                    description=QUESTION,
                    tags=["release"],
                )
            ],
            supported_interfaces=[
                pb.AgentInterface(
                    url=f"http://127.0.0.1:{port}/rpc",
                    protocol_binding="JSONRPC",
                    protocol_version="1.0",
                )
            ],
        )
        app = diagnosis_app(card, "/rpc", executor=executor, task_store=store)
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", port))
            async with serve(app, listener):
                yield
    finally:
        await engine.dispose()


async def exercise(bundle, left, right, home, via_relay, typescript):
    node = bundle / "bin/agentanycastd"
    owner, caller = home / "owner", home / "caller"
    upstream, port = unused_port(), unused_port()
    async with AsyncExitStack() as stack:
        circuit = await stack.enter_async_context(
            relay(bundle / "bin/agentanycast-relay" if via_relay else None, home)
        )
        listen = f"/ip4/127.0.0.1/tcp/{unused_port()}"
        transport = ["--relay", circuit] if circuit else ["--listen", listen]
        await prepare(
            bundle,
            "owner",
            owner,
            "--path",
            "/a2a",
            "--upstream",
            f"http://127.0.0.1:{upstream}/rpc",
            *transport,
        )
        identity = await stack.enter_async_context(start(node, owner, reserve=via_relay))
        await prepare(
            bundle,
            "caller",
            caller,
            "--path",
            "/a2a",
            "--port",
            port,
            "--owner",
            identity if circuit else listen + "/p2p/" + identity,
            *(transport if circuit else []),
        )

        async def cli(
            action, message, text=None, reply=None, token="test-client-a-rotated", fail=False
        ):
            options = []
            if text:
                options.extend(["--text", text])
            if reply:
                options.extend(["--reply-to", reply])
            child = await asyncio.create_subprocess_exec(
                str(Path(sys.executable).with_name("agentanycast")),
                "task",
                action,
                message,
                *options,
                env=dict(
                    os.environ,
                    AGENTANYCAST_A2A_URL=f"http://127.0.0.1:{port}/a2a",
                    AGENTANYCAST_A2A_TOKEN=token,
                    AGENTANYCAST_A2A_SERVICE=identity + "/a2a",
                    AGENTANYCAST_A2A_SUBJECT="client-a",
                    AGENTANYCAST_A2A_TENANT="",
                    AGENTANYCAST_A2A_JOURNAL=str(home / "client.sqlite"),
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, err = await child.communicate()
            finally:
                if child.returncode is None:
                    child.kill()
                    await child.wait()
            assert child.returncode == int(fail), (out, err)
            result = json.loads(out)
            if fail:
                assert "error" in result and "task" not in result
                return result
            return result["task"]

        async with (
            application(upstream, home, ReleaseKnowledge(left, right)),
            start(node, caller) as peer,
        ):
            grant = ["-peer", peer, "-path", "/a2a"]
            await pair(node, owner, "allow", *grant, "-ttl", "5m")
            if typescript:
                transfer = await cli("submit", "transfer", QUESTION, token="test-client-a")
            for name in ("restricted", "old", "policy", "summary"):
                waiting = await cli("submit", name, QUESTION, token="test-client-a")
                assert waiting["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
            rejected = await cli("answer", "denied", "differences", "restricted")
            assert rejected["status"]["state"] == "TASK_STATE_REJECTED" and not rejected.get(
                "artifacts"
            )
        assert await stack.enter_async_context(start(node, caller)) == peer
        async with application(upstream, home, ReleaseKnowledge(left, right)):
            await cli("show", "summary", token="test-client-b", fail=True)
            summary = await cli("answer", "approved", "counts", "summary")
            assert summary["id"] == waiting["id"] and summary["contextId"] == waiting["contextId"]
            counts = json.loads(summary["artifacts"][0]["parts"][0]["text"])
            assert set(counts) == {"scope", "counts", "common", "samePinsAndHashes", "lockSha256"}
            assert counts["lockSha256"] == [left[1], right[1]]
            if typescript:
                denied = await cli("show", "transfer", token="test-client-b", fail=True)
                assert denied["httpStatus"] == 200 and "visibility" in denied["error"], denied
                process = await asyncio.create_subprocess_exec(
                    "node",
                    Path(__file__).with_name("answer_task.mts"),
                    str(port),
                    transfer["id"],
                    stdout=asyncio.subprocess.PIPE,
                )
                try:
                    output, _ = await process.communicate()
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                assert process.returncode == 0
                remote = json.loads(output)
                local = await cli("show", "transfer")
                assert remote["id"] == local["id"] == transfer["id"]
                assert remote["contextId"] == local["contextId"] == transfer["contextId"]
                assert remote["artifacts"] == local["artifacts"]
                assert json.loads(local["artifacts"][0]["parts"][0]["text"]) == counts
                denied = await cli("show", "transfer", token="test-client-b", fail=True)
                assert denied["httpStatus"] == 200 and "visibility" in denied["error"], denied
        async with application(upstream, home, ReleaseKnowledge(right, left)):
            stale = await cli("answer", "stale", "counts", "old")
            assert stale["status"]["state"] == "TASK_STATE_REJECTED" and not stale.get("artifacts")
        async with application(upstream, home, ReleaseKnowledge(left, right, disclose_names=True)):
            await cli("submit", "withdraw", QUESTION)
            for name, answer in (("policy", "differences"), ("withdraw", "decline")):
                refused = await cli("answer", name + "-reply", answer, name)
                assert refused["status"]["state"] == "TASK_STATE_REJECTED"
                assert not refused.get("artifacts")
            request = await cli("submit", "details", QUESTION)
            details = await cli("answer", "names", "differences", "details")
            assert details["id"] == request["id"]
            recovered = await cli("show", "details")
            assert recovered["artifacts"] == details["artifacts"]
            report = json.loads(recovered["artifacts"][0]["parts"][0]["text"])
            assert report["counts"] == counts["counts"]
            assert report["lockSha256"] == counts["lockSha256"]
            assert all(
                len(names) == counts["counts"][group] for group, names in report["packages"].items()
            )
            await pair(node, owner, "revoke", *grant)
            assert (await cli("show", "details", fail=True))["httpStatus"] == 403
        paths = [
            event["addr"]
            for line in (caller / "logs").read_text().splitlines()
            if (event := json.loads(line)).get("msg") == "peer connected"
            and event["peer"] == identity
        ]
        assert paths and all(("/p2p-circuit" in path) == via_relay for path in paths)
        return {
            "relay": via_relay,
            "transfer": transfer["id"] if typescript else None,
            "summary": summary["id"],
            "details": details["id"],
            "report": report,
        }


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("local", type=Path)
    parser.add_argument("other", type=Path)
    parser.add_argument("left")
    parser.add_argument("right")
    parser.add_argument("--typescript", action="store_true")
    args = parser.parse_args()
    if not __debug__ or os.environ.get("PYTHONPATH"):
        parser.error("Enable assertions and unset PYTHONPATH")
    reports = []
    for via_relay in (False, True):
        with TemporaryDirectory(dir="/tmp", prefix="aa-scope-") as tmp:
            async with asyncio.timeout(180):
                result = await exercise(
                    args.local.resolve(),
                    (args.local / "requirements.txt", args.left),
                    (args.other / "requirements.txt", args.right),
                    Path(tmp),
                    via_relay,
                    args.typescript,
                )
                print(json.dumps(result), flush=True)
                reports.append(result["report"])
    assert reports[0] == reports[1]


if __name__ == "__main__":
    asyncio.run(main())
