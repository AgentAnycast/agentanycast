"""Exercise a native local model as a bounded MCP host and a message-only upstream."""

import asyncio
import json
import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from mcp import StdioServerParameters
from mcp.client import Client
from starlette.responses import JSONResponse
from starlette.routing import Route

from ambiguous_submission import RecordedDiagnosis
from private_http import serve
from standard_protocols import EVIDENCE, QUESTION, diagnosis_app, diagnosis_card


async def command(*args, text="", env=None, error=False):
    proc = await asyncio.create_subprocess_exec(*args, stdin=-1, stdout=-1, env=env)
    try:
        data, _ = await asyncio.wait_for(proc.communicate(text.encode()), 30)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    assert bool(proc.returncode) == error, data[:300]
    return data.decode().strip()


async def exercise(home, binary):
    calls = []

    async def instant(request):
        body = await request.json()
        if body["method"] != "SendMessage":
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "error": {"code": -32601, "message": "unsupported"},
                }
            )
        calls.append(body["params"]["message"]["messageId"])
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "message": {
                        "messageId": str(uuid4()),
                        "contextId": body["params"]["message"]["contextId"],
                        "role": "ROLE_AGENT",
                        "parts": [{"text": "synthetic receipt"}],
                    }
                },
            }
        )

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "AGENTANYCAST_A2A_URL": url + "/a2a",
            "AGENTANYCAST_A2A_SUBJECT": "client-a",
            "AGENTANYCAST_A2A_SERVICE": "partner/diagnostics",
            "AGENTANYCAST_A2A_TOKEN": "test-client-a",
            "AGENTANYCAST_WORK_FILE": str(home / "work.sqlite"),
            "AGENTANYCAST_WORK_WRITER": "coordinated",
        }
        cli = Path(sys.executable).with_name("agentanycast")
        owner = RecordedDiagnosis()
        app = diagnosis_app(
            diagnosis_card(url + "/a2a", "JSONRPC"), "/a2a", executor=owner
        )
        app.router.routes.append(Route("/instant", instant, methods=["POST"]))
        async with serve(app, listener):
            immediate = {
                **env,
                "AGENTANYCAST_A2A_SERVICE": "partner/instant",
                "AGENTANYCAST_A2A_URL": url + "/instant",
                "AGENTANYCAST_A2A_JOURNAL": str(home / "instant.sqlite"),
            }
            result = json.loads(
                await command(
                    cli, "task", "submit", "first", "--text", "test", env=immediate
                )
            )
            assert (
                result["message"]["parts"][0]["text"] == "synthetic receipt"
                and "task" not in result
            )
            later = json.loads(
                await command(cli, "task", "show", "first", env=immediate, error=True)
            )
            assert "direct reply" in later["error"] and calls == ["first"]
            print("immediate: one response, no recoverable task")
            task = json.loads(
                await command(
                    cli, "work", "start", text="Check approved build", env=env
                )
            )["task"]
            env["AGENTANYCAST_A2A_TOKEN"] = "test-client-a-rotated"
            args = [
                "-I",
                "-B",
                "-m",
                "agentanycast_mcp.paired",
                "--work",
                "--allow",
                "answer",
            ]
            async with Client(
                StdioServerParameters(command=sys.executable, args=args, env=env),
                cache=None,
                read_timeout_seconds=45,
            ) as client:
                tools = {tool.name for tool in (await client.list_tools()).tools}
                assert tools == {"work_status", "work_answer"}
                signal = "The status has not been read."
                params = {}
                for allowed in ("work_status", "work_answer"):
                    chosen = await command(binary, "host", signal)
                    if chosen != allowed or chosen not in tools:
                        raise RuntimeError(
                            "Model did not choose the currently approved tool. Stopped."
                        )
                    response = await client.call_tool(chosen, params)
                    assert not response.is_error
                    value = json.loads(response.content[0].text)
                    current = value["task"]
                    assert all(current[key] == task[key] for key in ("id", "contextId"))
                    if chosen == "work_status":
                        assert "answer" in value["actions"] and current == task
                        question = current["status"]["message"]["parts"][0]["text"]
                        assert question == QUESTION
                        signal = "Status already read. " + question
                        params = {
                            "revision": value["revision"],
                            "text": "isolated runner",
                        }
                    print(chosen)
                assert current["artifacts"][0]["parts"][0]["text"] == EVIDENCE
                assert len(owner.executions) == 2


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Enable assertions")
    with TemporaryDirectory() as directory:
        asyncio.run(exercise(Path(directory), Path(sys.argv[1]).resolve(strict=True)))
