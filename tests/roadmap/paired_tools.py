"""Verify local MCP tools against a separate A2A service with or without paired nodes."""

import argparse
import asyncio
import json
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import StdioServerParameters
from mcp.client import Client

HERE = Path(__file__).resolve().parent
BUNDLED = (HERE / "preview").is_dir()
if BUNDLED:
    sys.path.insert(0, str(HERE / "preview"))

from ambiguous_submission import RecordedDiagnosis
from private_http import daemon, export, import_route, relay, serve, unused_port
from standard_protocols import EVIDENCE, QUESTION, diagnosis_app, diagnosis_card

BRIDGE = (
    HERE / "paired.py"
    if BUNDLED
    else HERE.parents[2] / "agentanycast-mcp/src/agentanycast_mcp/paired.py"
)


async def call(client, name, *, error=False, **params):
    result = await client.call_tool("a2a_" + name, params)
    assert result.is_error == error, result
    return json.loads(result.content[0].text)


@asynccontextmanager
async def route(node, circuit, home, app, port):
    if node is None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", port))
            async with serve(app, listener):
                yield "fixture"
        return

    async with daemon(node, home / "caller", direct=False) as (caller, _):
        pass
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        async with (
            serve(app, listener) as upstream,
            daemon(
                node,
                home / "owner",
                export("/a2a", upstream + "/rpc", caller),
                direct=not circuit,
                relay_address=circuit,
                relay_enabled=bool(circuit),
            ) as (owner, direct),
            daemon(
                node,
                home / "caller",
                import_route(
                    "/a2a",
                    port,
                    f"{circuit}/p2p-circuit/p2p/{owner}" if circuit else direct,
                ),
                direct=False,
                relay_enabled=bool(circuit),
            ),
        ):
            yield owner


async def exercise(node, circuit, home):
    executor = RecordedDiagnosis()
    port = unused_port()
    url = f"http://127.0.0.1:{port}/a2a"
    app = diagnosis_app(
        diagnosis_card(url, "JSONRPC"), "/rpc" if node else "/a2a", executor=executor
    )

    def environment(token):
        env = {
            "AGENTANYCAST_A2A_SERVICE": owner + "/a2a",
            "AGENTANYCAST_A2A_SUBJECT": "client-a",
            "AGENTANYCAST_A2A_JOURNAL": str(home / "journal.sqlite"),
        }
        if token:
            env.update(AGENTANYCAST_A2A_URL=url, AGENTANYCAST_A2A_TOKEN=token)
        return env

    def session(*permissions, token="test-client-a"):
        env = environment(token)
        args = ["-I", "-B"]
        if node is None and not BUNDLED:
            args.extend(["-m", "agentanycast_mcp.paired"])
        else:
            args.append(str(BRIDGE))
        for permission in permissions:
            args.extend(["--allow", permission])
        return Client(
            StdioServerParameters(command=sys.executable, args=args, env=env),
            read_timeout_seconds=100,
            cache=None,
        )

    async with route(node, circuit, home, app, port) as owner:
        async with session("submit") as client:
            bad = await client.call_tool(
                "a2a_submit", {"message_id": "--endpoint", "text": "x"}
            )
            assert bad.is_error
            first = await call(
                client, "submit", message_id="job", text="Run the diagnostic."
            )
            task = first["task"]
            assert task["status"]["message"]["parts"][0]["text"] == QUESTION
            await call(client, "submit", message_id="stop", text="Run the diagnostic.")
        async with session(token="invalid") as client:
            denied = await call(client, "show", error=True, message_id="job")
            assert denied["httpStatus"] == 401
        async with session("answer", token="test-client-a-rotated") as client:
            pending = (await call(client, "pending"))["pending"]
            assert {entry["replyTo"] for entry in pending} == {"job", "stop"}
            assert (await call(client, "show", message_id="job"))["task"]["id"] == task[
                "id"
            ]
            for _ in range(2):
                answer = await call(
                    client,
                    "answer",
                    message_id="reply",
                    reply_to="job",
                    text="isolated runner",
                )
                assert answer["task"]["id"] == task["id"]
                assert answer["task"]["contextId"] == task["contextId"]
                assert answer["task"]["artifacts"][0]["parts"][0]["text"] == EVIDENCE
        # A different local client must be able to pick up exactly the same job.
        cli = await asyncio.create_subprocess_exec(
            str(Path(sys.executable).with_name("agentanycast")),
            "task",
            "show",
            "job",
            env=environment("test-client-a-rotated"),
            stdout=asyncio.subprocess.PIPE,
        )
        output, _ = await cli.communicate()
        assert cli.returncode == 0 and json.loads(output)["task"] == answer["task"]
        async with session("cancel") as client:
            assert (await call(client, "cancel", message_id="stop"))[
                "cancellation"
            ] == "confirmed"
            late = await call(client, "cancel", error=True, message_id="job")
            assert (
                late["cancellation"] == "not_canceled"
                and late["task"] == answer["task"]
            )
    async with session(token=None) as client:
        tools = await client.list_tools()
        assert {tool.name for tool in tools.tools} == {
            "a2a_history",
            "a2a_pending",
            "a2a_show",
        }
        assert (await client.call_tool("a2a_cancel", {"message_id": "job"})).is_error
        history = await call(client, "history")
        assert [item["messageId"] for item in history["calls"]] == [
            "reply",
            "stop",
            "job",
        ]
    assert [event[0] for event in executor.executions] == ["job", "stop", "reply"]
    print(
        json.dumps(
            {
                "relay": bool(circuit),
                "nodes": node is not None,
                "task": task["id"],
                "executions": len(executor.executions),
                "offlineCalls": len(history["calls"]),
                "denied": denied["httpStatus"],
            }
        )
    )


async def main(bundle):
    if bundle is None:
        with TemporaryDirectory() as tmp:
            await exercise(None, None, Path(tmp))
        return
    for via_relay in (False, True):
        with TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp)
            binary = bundle / "bin/agentanycast-relay" if via_relay else None
            async with relay(binary, home) as circuit:
                await exercise(bundle / "bin/agentanycastd", circuit, home)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--no-nodes", action="store_true", help="Use a loopback A2A service directly"
    )
    if not BUNDLED:
        parser.add_argument("bundle", type=Path, nargs="?")
    if not __debug__:
        parser.error("Enable assertions")
    args = parser.parse_args()
    if BUNDLED and not sys.dont_write_bytecode:
        parser.error("Run with python -B")
    bundle = HERE / "preview" if BUNDLED else args.bundle
    if not BUNDLED and args.no_nodes == (bundle is not None):
        parser.error("Supply either a preview directory or --no-nodes")
    asyncio.run(main(None if args.no_nodes else bundle.resolve()))
