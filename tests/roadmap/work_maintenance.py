"""Exercise two locked environments and a stopped writer's private backup."""

import asyncio
import hashlib
import json
import os
import shutil
import socket
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import StdioServerParameters
from mcp.client import Client
from starlette.authentication import AuthenticationError

from ambiguous_submission import RecordedDiagnosis
from private_http import serve
from standard_protocols import (
    EVIDENCE,
    FixtureAuthentication,
    diagnosis_app,
    diagnosis_card,
)

HERE = Path(__file__).resolve().parent
PREVIOUS = "e6f9f66136c816745b9d65817da91d61d957fb16e02e4dcd0552553c5a197b76"
CURRENT = "8bb5376d2006950386f8c6427613334a2acadc5f559cb80e638d00b4df957e37"


class RotatingGrant(FixtureAuthentication):
    revoked = False

    async def authenticate(self, connection):
        if (
            self.revoked
            and connection.headers.get("Authorization") == "Bearer test-client-a"
        ):
            raise AuthenticationError("The initial credential was revoked")
        return await super().authenticate(connection)


async def exercise(home, previous):
    if (
        previous.name != "click-8.4.2-py3-none-any.whl"
        or hashlib.sha256(previous.read_bytes()).hexdigest() != PREVIOUS
    ):
        raise ValueError("Expected approved Click 8.4.2 wheel")
    deps = home / "wheels"
    deps.mkdir()
    shutil.copyfile(previous, deps / previous.name)
    lock = (HERE / "requirements.txt").read_text()
    oldlock = lock.replace(
        "click==8.5.1 --hash=sha256:" + CURRENT,
        "click==8.4.2 --hash=sha256:" + PREVIOUS,
    )
    if oldlock == lock:
        raise ValueError("Check release lock")
    (home / "old.txt").write_text(oldlock)
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "PIP_CONFIG_FILE": os.devnull}
    times = {}

    async def run(phase, *args, extra=None, text="", error=False):
        start = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            *args, env={**env, **(extra or {})}, cwd=home, stdin=-1, stdout=-1
        )
        try:
            output, _ = await asyncio.wait_for(proc.communicate(text.encode()), 90)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if bool(proc.returncode) != error:
            raise RuntimeError(
                phase + " unexpected exit status " + str(proc.returncode)
            )
        times[phase] = round(time.monotonic() - start, 3)
        return output

    old, new = home / "old", home / "new"

    async def install(folder, req):
        py = folder / "bin/python"
        await run(folder.name + "Env", sys.executable, "-I", "-m", "venv", folder)
        await run(
            folder.name + "Install",
            py,
            "-I",
            "-m",
            "pip",
            "--isolated",
            "install",
            "--no-index",
            "--no-cache-dir",
            "--require-hashes",
            "--find-links",
            HERE / "wheels",
            "--find-links",
            deps,
            "-r",
            req,
        )
        await run(folder.name + "Check", py, "-I", "-m", "pip", "check")

    await install(old, home / "old.txt")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/a2a"
        executor = RecordedDiagnosis()
        grant = RotatingGrant()
        app = diagnosis_app(
            diagnosis_card(url, "JSONRPC"),
            "/a2a",
            executor=executor,
            auth_backend=grant,
        )
        record = home / "private" / "work.sqlite"
        record.parent.mkdir(mode=0o700)

        def config(token):
            return {
                "AGENTANYCAST_A2A_URL": url,
                "AGENTANYCAST_A2A_SERVICE": "partner/diagnostics",
                "AGENTANYCAST_A2A_SUBJECT": "client-a",
                "AGENTANYCAST_A2A_TOKEN": token,
                "AGENTANYCAST_WORK_FILE": str(record),
                "AGENTANYCAST_WORK_WRITER": "coordinated",
                "AGENTANYCAST_WORK_SUMMARY": "local",
            }

        async def operate(
            phase, folder, action, *args, token="test-client-a-rotated", **kwargs
        ):
            extra = config(token)
            return json.loads(
                await run(
                    phase,
                    folder / "bin/agentanycast",
                    "work",
                    action,
                    *args,
                    extra=extra,
                    **kwargs,
                )
            )

        async with serve(app, listener):
            started = await operate(
                "start",
                old,
                "start",
                token="test-client-a",
                text="Investigate the approved build",
            )
            original = started["task"]
            start = time.monotonic()
            shutil.copytree(record.parent, home / "backup")
            shutil.rmtree(record.parent)
            times["backup"] = round(time.monotonic() - start, 3)
            await install(new, HERE / "requirements.txt")
            assert "error" in await operate("missing", new, "status", error=True)
            assert not record.exists()
            start = time.monotonic()
            shutil.copytree(home / "backup", record.parent)
            times["restore"] = round(time.monotonic() - start, 3)
            grant.revoked = True
            denied = await operate(
                "revoked", new, "status", token="test-client-a", error=True
            )
            assert denied["kind"] == "authentication" and "task" not in denied
            upgraded = await operate("upgradeRead", new, "status")
            assert upgraded["task"] == original
            rollback = await operate("rollback", old, "status")
            assert rollback["task"] == original
            done = await operate(
                "answer",
                new,
                "answer",
                "--revision",
                upgraded["revision"],
                text="isolated runner",
            )
            assert (
                done["task"]["id"] == original["id"]
                and done["task"]["artifacts"][0]["parts"][0]["text"] == EVIDENCE
            )
            assert (await operate("rollbackRead", old, "status"))["task"] == done[
                "task"
            ]
            assert len(executor.executions) == 2
    disconnected = await operate("offline", new, "status", error=True)
    assert disconnected["kind"] == "transport" and "task" not in disconnected
    before = record.read_bytes()
    local = await operate("local", new, "local", token="")
    assert local["lastVerified"]["state"] == "TASK_STATE_COMPLETED"
    assert local["lastAttemptEvidence"] == "seen-in-history"
    assert local["live"] is False and local["actions"] == []
    assert "revision" not in local and "task" not in local
    params = StdioServerParameters(
        command=str(new / "bin/python"),
        args=["-I", "-B", "-m", "agentanycast_mcp.paired", "--work"],
        env={**env, **config("")},
    )
    async with Client(params, cache=None, read_timeout_seconds=30) as client:
        assert {t.name for t in (await client.list_tools()).tools} == {
            "work_local",
            "work_status",
        }
        reply = await client.call_tool("work_local", {})
        assert not reply.is_error and json.loads(reply.content[0].text) == local
    assert record.read_bytes() == before
    start = time.monotonic()
    for folder in (old, new):
        shutil.rmtree(folder)
    times["uninstall"] = round(time.monotonic() - start, 3)
    assert record.is_file() and not old.exists() and not new.exists()
    print(
        json.dumps(
            {"seconds": times, "executions": len(executor.executions), "retained": True}
        )
    )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Enable assertions")
    with TemporaryDirectory() as directory:
        asyncio.run(exercise(Path(directory), Path(sys.argv[1])))
