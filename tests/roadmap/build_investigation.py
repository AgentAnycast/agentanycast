"""Controlled S3 trial. Run with the offline Work preview interpreter."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from mcp import StdioServerParameters
from mcp.client import Client

from private_http import serve
from standard_protocols import (
    Diagnosis,
    TaskUpdater,
    diagnosis_app,
    diagnosis_card,
    new_task_from_user_message,
    pb,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "examples/13-build-investigation"))
import investigate as case


class Owner(Diagnosis):
    def __init__(self, binary, sample):
        super().__init__()
        self.binary = binary
        self.sample = sample
        self.pending = None
        self.seconds = None

    async def execute(self, context, queue):
        update = TaskUpdater(queue, context.task_id, context.context_id)
        if context.current_task is None:
            await queue.enqueue_event(new_task_from_user_message(context.message))
            if context.get_user_input() != case.REQUEST or self.pending is not None:
                return await update.reject()
            self.pending = context.task_id, time.monotonic() + 120
            return await update.requires_input(
                pb.Message(
                    role=pb.ROLE_AGENT,
                    message_id=str(uuid4()),
                    parts=[pb.Part(text=case.QUESTION)],
                )
            )
        start = time.monotonic()
        if (
            not self.pending
            or context.task_id != self.pending[0]
            or start >= self.pending[1]
            or context.get_user_input() != case.TARGET
        ):
            return await update.reject()
        self.pending = None
        try:
            report = await case.investigate(self.binary, *self.sample, context.task_id)
        except (OSError, TimeoutError, subprocess.TimeoutExpired):
            return await update.failed()
        self.seconds = time.monotonic() - start
        await update.add_artifact(
            [pb.Part(text=json.dumps(report), media_type="application/json")],
            name="offline-check",
        )
        await update.complete()


async def exercise(root, home, url, owner, answer):
    home.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "AGENTANYCAST_A2A_URL": url,
        "AGENTANYCAST_A2A_SERVICE": "partner/diagnostics",
        "AGENTANYCAST_A2A_SUBJECT": "client-a",
        "AGENTANYCAST_WORK_FILE": str(home / "case.sqlite"),
        "AGENTANYCAST_WORK_WRITER": "coordinated",
    }
    start = time.monotonic()
    cli = await asyncio.create_subprocess_exec(
        str(Path(sys.executable).with_name("agentanycast")),
        "work",
        "start",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        env=dict(env, AGENTANYCAST_A2A_TOKEN="test-client-a"),
    )
    data, _ = await cli.communicate(case.REQUEST.encode())
    assert cli.returncode == 0, data
    task = json.loads(data)["task"]
    submitted = time.monotonic()
    env["AGENTANYCAST_A2A_TOKEN"] = "test-client-a-rotated"
    args = ["-I", "-B", "-m", "agentanycast_mcp.paired", "--work", "--allow", "answer"]
    async with Client(
        StdioServerParameters(command=sys.executable, args=args, env=env),
        cache=None,
        read_timeout_seconds=60,
    ) as client:

        async def call(tool, **params):
            reply = await client.call_tool(tool, params)
            assert not reply.is_error, reply
            return json.loads(reply.content[0].text)

        current = await call("work_status")
        assert (
            current["task"] == task
            and task["status"]["message"]["parts"][0]["text"] == case.QUESTION
        )
        expired = answer == "expired"
        if expired:
            # Simulate expiry after the last status read, before approval arrives.
            assert owner.pending[0] == task["id"]
            owner.pending = (task["id"], time.monotonic())
            answer = case.TARGET
        resumed = time.monotonic()
        result = (await call("work_answer", text=answer, revision=current["revision"]))[
            "task"
        ]
        assert all(result[k] == task[k] for k in ("id", "contextId"))
        received = time.monotonic()
        if expired or answer != case.TARGET:
            assert (
                owner.seconds is None
                and not result.get("artifacts")
                and result["status"]["state"].endswith("REJECTED")
            )
            return
        report = json.loads(result["artifacts"][0]["parts"][0]["text"])
        action = await case.apply(owner.binary, report, task["id"], root)
        print(
            json.dumps(
                {
                    "mode": "model" if owner.binary else "rules",
                    "input": report["input"],
                    "check": report["check"],
                    "observation": report["observation"],
                    "action": action,
                    "seconds": [
                        round(t, 3)
                        for t in (
                            submitted - start,
                            resumed - submitted,
                            received - resumed,
                            owner.seconds,
                            time.monotonic() - received,
                        )
                    ],
                }
            ),
            flush=True,
        )
        if not owner.binary:
            assert action == (
                "restorePinnedWheel"
                if owner.sample[0].name == case.SDK
                else "selectTargetBuild"
            )
            for key, value, reason in [
                ("task", "other", "scope"),
                ("version", case.OLD, "version"),
                ("issued", int(time.time()) - 300, "expired"),
                ("target", "other", "scope"),
                ("observation", "unknown", "insufficient"),
                ("url", "untrusted", "scope"),
            ]:
                assert (
                    await case.apply(None, {**report, key: value}, task["id"], root)
                    == reason
                )


async def main():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        samples = case.samples(ROOT.parent / "dist", root)
        modes = [None] + [Path(arg).resolve(strict=True) for arg in sys.argv[1:]]
        for i, (binary, sample, answer) in enumerate(
            [(None, samples[0], "decline"), (None, samples[0], "expired")]
            + [(mode, s, case.TARGET) for mode in modes for s in samples]
        ):
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                url = f"http://127.0.0.1:{listener.getsockname()[1]}/a2a"
                owner = Owner(binary, sample)
                async with serve(
                    diagnosis_app(
                        diagnosis_card(url, "JSONRPC"), "/a2a", executor=owner
                    ),
                    listener,
                ):
                    await exercise(root, root / str(i), url, owner, answer)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Enable assertions")
    asyncio.run(main())
