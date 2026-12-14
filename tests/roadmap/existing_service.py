"""S1 offline smoke test with the upstream Python hello-world sample on loopback."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from mcp import StdioServerParameters
from mcp.client import Client

from upstream_a2a import UPSTREAM, server


async def exercise(command, home):
    journal = home / "calls.db"
    env = {
        "AGENTANYCAST_A2A_URL": UPSTREAM,
        "AGENTANYCAST_A2A_SERVICE": "fixture/hello",
        "AGENTANYCAST_A2A_SUBJECT": "service",
        "AGENTANYCAST_A2A_TOKEN": "fixture",
        "AGENTANYCAST_A2A_JOURNAL": str(journal),
    }
    python = Path(sys.executable)
    message = str(uuid4())
    text = "check " + message
    expected = f"Hello, World! I have received your request ({text})"

    async def cli(*args):
        process = await asyncio.create_subprocess_exec(
            str(python.with_name("agentanycast")),
            "task",
            *args,
            env={"HOME": str(home), "PATH": os.environ["PATH"], **env},
            stdout=asyncio.subprocess.PIPE,
        )
        out, _ = await process.communicate()
        return process.returncode, json.loads(out)

    log = home / "owner.log"
    async with server(command, log):
        code, check = await cli("check")
        print("preflight", check, flush=True)
        assert not journal.exists()
        assert (code == 0 and check.get("listTasks")) or (
            code == 1 and check.get("kind") == "unsupported"
        )
        code, response = await cli("submit", message, "--text", text)
        assert code == 0, response
        task = response["task"]
        assert task["artifacts"][0]["parts"][0]["text"] == expected
        params = StdioServerParameters(
            command=sys.executable,
            args=["-I", "-B", "-m", "agentanycast_mcp.paired"],
            env=env,
        )
        async with Client(params, cache=None, read_timeout_seconds=45) as client:
            reply = await client.call_tool("a2a_show", {"message_id": message})
            assert not reply.is_error, reply
            retrieved = json.loads(reply.content[0].text)["task"]
            # The journal requests historyLength=0 after acknowledgement.
            assert not retrieved.get("history")
            assert {k: v for k, v in retrieved.items() if k != "history"} == {
                k: v for k, v in task.items() if k != "history"
            }
    assert log.read_text().count(expected) == 1
    print(
        json.dumps(
            {
                "task": task["id"],
                "executions": 1,
                "nodes": 0,
                "caller": "CLI",
                "reader": "MCP",
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python", type=Path)
    parser.add_argument("sample", type=Path)
    args = parser.parse_args()
    if not __debug__ or os.getenv("PYTHONPATH"):
        parser.error("Enable assertions and unset PYTHONPATH")
    with TemporaryDirectory() as tmp:
        asyncio.run(
            exercise(
                [args.python.absolute(), "-B", "-u", args.sample.resolve()], Path(tmp)
            )
        )
