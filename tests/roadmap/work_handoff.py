"""Exercise two installed clients using a host-selected work record and no call journal."""

import argparse
import asyncio
import json
import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import StdioServerParameters
from mcp.client import Client

from ambiguous_submission import RecordedDiagnosis
from private_http import serve
from standard_protocols import EVIDENCE, QUESTION, diagnosis_app, diagnosis_card


async def exercise(home, url, first, executor, *, practice=False):
    home.mkdir()
    path = home / "case.sqlite"
    text = "Investigate the approved build"
    before = len(executor.executions)

    async def call(
        mode,
        action,
        *,
        token="test-client-a-rotated",
        revision="",
        writer=True,
        **changes,
    ):
        env = {
            "AGENTANYCAST_A2A_URL": url,
            "AGENTANYCAST_A2A_SERVICE": "partner/diagnostics",
            "AGENTANYCAST_A2A_SUBJECT": "client-a",
            "AGENTANYCAST_A2A_TOKEN": token,
            "AGENTANYCAST_WORK_FILE": str(path),
            "AGENTANYCAST_WORK_WRITER": "coordinated" if writer else "",
            "AGENTANYCAST_A2A_JOURNAL": str(home / (mode + ".sqlite")),
            **changes,
        }
        params = {}
        if action == "start":
            params["text"] = text
        if action == "answer":
            params["text"] = "isolated runner"
        if revision:
            params["revision"] = revision
        if mode == "cli":
            args = ["--revision", revision] if revision else []
            proc = await asyncio.create_subprocess_exec(
                str(Path(sys.executable).with_name("agentanycast")),
                "work",
                action,
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env={"PATH": os.environ["PATH"], "HOME": str(home), **env},
            )
            out, _ = await proc.communicate(params.get("text", "").encode())
            data = json.loads(out)
            assert bool(proc.returncode) == bool(data.get("error"))
            return data
        args = ["-I", "-B", "-m", "agentanycast_mcp.paired", "--work"]
        if action == "status" and writer:
            args.extend(["--allow", "answer"])
        elif action != "status":
            args.extend(["--allow", "submit" if action == "start" else action])
        async with Client(
            StdioServerParameters(command=sys.executable, args=args, env=env),
            cache=None,
            read_timeout_seconds=60,
        ) as client:
            tools = await client.list_tools()
            assert {t.name for t in tools.tools} == (
                {"work_status", "work_answer"}
                if action == "status" and writer
                else {"work_status", "work_" + action}
            )
            reply = await client.call_tool("work_" + action, params)
            data = json.loads(reply.content[0].text)
            assert reply.is_error == bool(data.get("error")), data
            return data

    other = "mcp" if first == "cli" else "cli"
    if practice:
        print("仅运行本地合成练习。你获准调查隔离构建机，不能提交真实数据。")
        if input("用 CLI 委托检查？[y/N] ").strip().lower() != "y":
            print("已退出，未委托。")
            return
    start = await call(first, "start", token="test-client-a")
    assert "task" in start, start
    task = start["task"]
    assert task["status"]["message"]["parts"][0]["text"] == QUESTION
    assert "history" not in task
    if practice:
        print("CLI 已退出。MCP 助手正在打开原工作。")
        failure = await call(other, "status", token="invalid")
        assert failure.get("kind") == "authentication" and "task" not in failure
        print(failure["error"])
        if (
            input(
                "下一步选 1 重新提交、2 重新登录原账户、3 换服务，其他键退出。"
            ).strip()
            != "2"
        ):
            print("停止。原任务仍在等待。没有再次发送。")
            return
        current = await call(other, "status")
        assert current["task"] == task and "answer" in current["actions"]
        print(
            "partner/diagnostics · 待答复 ·",
            task["status"]["message"]["parts"][0]["text"],
        )
        if input("选 1 生产机、2 隔离构建机，其他键退出。").strip() != "2":
            print("停止。未授权或未确认，未发送答复。")
            return
        result = await call(other, "answer", revision=current["revision"])
        completed = result["task"]
        assert all(completed[k] == task[k] for k in ("id", "contextId"))
        evidence = completed["artifacts"][0]["parts"][0]["text"]
        assert evidence == EVIDENCE and len(executor.executions) == before + 2
        print("已恢复原任务。一次提交，一次答复。", evidence)
        print("仅证明交接成功。证据没有版本和检查结果，不足以批准发布。")
        return
    assert "error" in await call("cli", "start")
    for changes in [
        {"token": "test-client-b"},
        {"token": "invalid"},
        {"AGENTANYCAST_A2A_TENANT": "different"},
        {"AGENTANYCAST_A2A_SERVICE": "elsewhere"},
        {"AGENTANYCAST_A2A_SUBJECT": "client-b"},
    ]:
        rejected = await call("cli", "status", **changes)
        assert "error" in rejected and "task" not in rejected, rejected
    read = await call(other, "status", writer=False)
    assert read["actions"] == ["status"]
    assert "error" in await call(
        "cli", "answer", revision=read["revision"], writer=False
    )
    assert "error" in await call("cli", "answer", revision="stale")
    current = await call(other, "status")
    assert current["task"] == task and "answer" in current["actions"]
    revision = current["revision"]
    assert len(executor.executions) == before + 1
    result = await call(other, "answer", revision=revision)
    assert "task" in result, result
    completed = result["task"]
    assert completed["id"] == task["id"] and completed["contextId"] == task["contextId"]
    assert completed["artifacts"][0]["parts"][0]["text"] == EVIDENCE
    assert "error" in await call("cli", "cancel", revision=revision)
    assert (await call(first, "status"))["task"] == completed
    assert len(executor.executions) == before + 2
    assert not (home / "cli.sqlite").exists() and not (home / "mcp.sqlite").exists()
    assert all(
        s.encode() not in path.read_bytes()
        for s in (text, "test-client-a", "isolated runner", EVIDENCE)
    )
    # A deliberate recheck must have its own operation, tied to the terminal task.
    child = {
        "AGENTANYCAST_WORK_FILE": str(home / "recheck.sqlite"),
        "AGENTANYCAST_WORK_PREVIOUS": str(path),
    }
    recheck = await call("cli", "start", **child)
    assert recheck["recheckOf"] == task["id"] and recheck["task"]["id"] != task["id"]
    assert len(executor.executions) == before + 3
    same = await call("cli", "status", **child)
    assert same == recheck
    cancel = await call("mcp", "cancel", revision=same["revision"], **child)
    assert cancel["cancellation"] == "confirmed", cancel
    assert (await call("cli", "status"))["task"] == completed
    race = {"AGENTANYCAST_WORK_FILE": str(home / "race.sqlite")}
    race_start = await call("cli", "start", **race)
    assert "task" in race_start
    rival = "answer" if first == "cli" else "cancel"
    results = await asyncio.gather(
        *(
            call("cli", operation, revision=race_start["revision"], **race)
            for operation in ("answer", rival)
        )
    )
    assert sum("error" in r for r in results) == 1, results
    known = await call("cli", "status", **race)
    state = known["task"]["status"]["state"]
    assert state in {"TASK_STATE_COMPLETED", "TASK_STATE_CANCELED"}
    assert len(executor.executions) == before + 4 + int(state == "TASK_STATE_COMPLETED")
    print(
        json.dumps(
            {
                "from": first,
                "to": other,
                "task": task["id"],
                "journal": False,
                "originalExecutions": 2,
                "recheckCanceled": True,
                "race": ["answer", rival, state],
            }
        ),
        flush=True,
    )


async def main(practice=False):
    with TemporaryDirectory() as directory, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/a2a"
        executor = RecordedDiagnosis()
        app = diagnosis_app(diagnosis_card(url, "JSONRPC"), "/a2a", executor=executor)
        async with serve(app, listener):
            if practice:
                return await exercise(
                    Path(directory) / "practice", url, "cli", executor, practice=True
                )
            for origin in ("cli", "mcp"):
                await exercise(Path(directory) / origin, url, origin, executor)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Enable assertions")
    parser = argparse.ArgumentParser()
    parser.add_argument("--practice", action="store_true")
    asyncio.run(main(parser.parse_args().practice))
