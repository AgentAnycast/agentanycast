"""Verify upstream data survives removal of a disposable project client."""

import argparse
import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from a2a.types import a2a_pb2 as pb

from service_check import rpc
from upstream_a2a import UPSTREAM, server


async def run(*args, env=None, text=""):
    proc = await asyncio.create_subprocess_exec(*args, stdin=-1, stdout=-1, env=env)
    data, _ = await proc.communicate(text.encode())
    assert proc.returncode == 0, data[-300:]
    return data


async def exercise(home, kit, command, field):
    dedicated = home / "install"
    await run(sys.executable, "-I", "-m", "venv", dedicated)
    await run(
        dedicated / "bin/python",
        "-I",
        "-m",
        "pip",
        "--isolated",
        "install",
        "--no-cache-dir",
        "--no-index",
        "--find-links",
        kit / "wheels",
        "--require-hashes",
        "-r",
        kit / "requirements.txt",
    )
    cli = dedicated / "bin/agentanycast"
    env = {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "AGENTANYCAST_A2A_URL": UPSTREAM,
        "AGENTANYCAST_A2A_SUBJECT": "sample",
        "AGENTANYCAST_A2A_SERVICE": "hello",
        "AGENTANYCAST_A2A_TOKEN": "fixture",
        "AGENTANYCAST_A2A_JOURNAL": str(home / "calls.db"),
        "AGENTANYCAST_WORK_FILE": str(home / "work.db"),
    }
    log = home / "service.log"
    async with server(command, log):
        text = "approved " + str(uuid4())
        task = json.loads(
            await run(cli, "task", "submit", "initial", "--text", text, env=env)
        )["task"]
        second = "work " + str(uuid4())
        work = json.loads(await run(cli, "work", "start", env=env, text=second))["task"]
        assert json.loads(await run(cli, "work", "status", env=env))["task"] == work
        shutil.rmtree(dedicated)
        assert not cli.exists()
        for original, request in ((task, text), (work, second)):
            retrieved = await rpc(
                UPSTREAM, "", "GetTask", {"id": original["id"]}, pb.Task
            )
            assert (
                retrieved.id == original["id"]
                and retrieved.context_id == original["contextId"]
            )
            parts = (
                retrieved.artifacts[0].parts
                if field == "artifact"
                else retrieved.status.message.parts
            )
            assert request in parts[0].text
        print(
            json.dumps({"result": field, "readAfterRemoval": 2, "work": work["id"]}),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("kit", type=Path)
    parser.add_argument("python", type=Path)
    parser.add_argument("hello", type=Path)
    parser.add_argument("go", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Enable assertions")
    for field, cmd in [
        ("artifact", [args.python.absolute(), "-B", args.hello.resolve()]),
        ("status", [args.go.resolve()]),
    ]:
        with TemporaryDirectory() as directory:
            asyncio.run(exercise(Path(directory), args.kit.resolve(), cmd, field))
