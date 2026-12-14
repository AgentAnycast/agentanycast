"""Fresh process Work and MCP integration with the installed intent preview."""

import asyncio
import http.client
import json
import os
import runpy
import select
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

from agentanycast.continuity import issue_view, write_record
from agentanycast.partnership import digest
from agentanycast.work import Work
from mcp import StdioServerParameters
from mcp.client import Client

OWNER = Path(__file__).resolve().parents[2] / "examples/14-private-compatibility"
START = "Compare SDK 1.0 and 1.1 on S7"


@contextmanager
def downstream(root, engine, extra):
    command = (
        [sys.executable, "-I", OWNER / "owner.py"]
        if engine == "python"
        else ["node", OWNER / "owner.mjs"]
    )
    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        text=True,
        cwd=root,
        env={"PATH": os.environ["PATH"], **extra},
    )
    try:
        assert select.select([proc.stdout], [], [], 10)[0]
        yield int(proc.stdout.readline())
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        proc.stdout.close()


@contextmanager
def crossing(port, sent, before, after):
    # Observe complete requests after the client has committed. Only synthetic
    # loopback tokens and the fixed sample are allowed in this test.
    class Forward(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            data = json.loads(raw)
            assert b"private-ticket" not in raw
            auth = self.headers["Authorization"]
            assert auth in {"Bearer trial", "Bearer rotated"}
            answer = False
            if data["method"] == "SendMessage":
                answer = bool(data["params"]["message"].get("taskId"))
                sent.append("answer" if answer else "start")
                if answer:
                    before()
            headers = {
                "Authorization": auth,
                "Content-Type": "application/json",
                "A2A-Version": "1.0",
            }
            with closing(
                http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            ) as conn:
                conn.request("POST", "/a2a", raw, headers)
                response = conn.getresponse()
                payload = response.read()
                if answer and response.status == 200:
                    after()
                self.send_response(response.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

    with HTTPServer(("127.0.0.1", 0), Forward) as listener:
        thread = threading.Thread(target=listener.serve_forever, args=(0.03,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{listener.server_port}/a2a"
        finally:
            listener.shutdown()
            thread.join()


async def call(env, via, action, text="", revision="", *, readonly=False):
    env = dict(env, AGENTANYCAST_A2A_TOKEN="trial" if action == "start" else "rotated")
    if via == "cli":
        args = ["--revision", revision] if revision else []
        p = await asyncio.to_thread(
            subprocess.run,
            [Path(sys.executable).with_name("agentanycast"), "work", action, *args],
            env=env,
            cwd=env["HOME"],
            input=text,
            text=True,
            capture_output=True,
            check=False,
            timeout=40,
        )
        result = json.loads(p.stdout)
        assert bool(p.returncode) == bool(result.get("error")), result
    else:
        args = ["-I", "-m", "agentanycast_mcp.paired", "--work"]
        if not readonly:
            args += ["--allow", "submit" if action == "start" else "answer"]
        async with Client(
            StdioServerParameters(command=sys.executable, args=args, env=env),
            cache=None,
            read_timeout_seconds=50,
        ) as client:
            params = {}
            if text:
                params["text"] = text
            if revision:
                params["revision"] = revision
            if readonly:
                assert [t.name for t in (await client.list_tools()).tools] == [
                    "work_status"
                ]
            reply = await client.call_tool("work_" + action, params)
            result = json.loads(reply.content[0].text)
            assert reply.is_error == bool(result.get("error"))
    assert "private-ticket" not in json.dumps(result)
    return result


async def exercise(base, engine, case):
    root = base / "owner"
    root.mkdir(mode=0o700)
    grant = uuid4().hex
    extra = {}
    trial = None
    if "--external" in sys.argv:
        adapter = runpy.run_path(str(OWNER.parent / "16-independent-job/exercise.py"))
        trial = adapter["Trial"](base, sample="00031791")
        (root / "business.json").write_text(
            json.dumps({"spec": trial.spec, "grant": grant, "key": trial.key})
        )
        extra = {
            "FIXTURE_CI_HOME": str(trial.ci),
            "FIXTURE_CI_AUTH": trial.credential,
            "FIXTURE_SERVICE_HOME": str(trial.service),
            "FIXTURE_PYTHON": sys.executable,
        }
    policy = {
        "grant": grant,
        "mode": "receipt",
        "read": True,
        "write": True,
        "expires": int(time.time()) + 600,
        "retain": int(time.time()) + 900,
        "sample": "00031791",
    }

    def update(**changes):
        policy.update(changes)
        (root / "policy.json").write_text(json.dumps(policy))

    update()
    path = base / "authority"
    journal = base / "work"
    sent = []

    def before():
        if case == "C70":
            update(write=False)

    def after():
        if case == "C71":
            write_record(
                path,
                "permit",
                dict(permit, revision="p3", withdrawn=True),
                previous="p2",
            )

    with (
        downstream(root, engine, extra) as port,
        crossing(port, sent, before, after) as endpoint,
    ):
        service = "downstream"
        env = {
            "HOME": str(base),
            "PATH": os.environ["PATH"],
            "AGENTANYCAST_WORK_FILE": str(journal),
            "AGENTANYCAST_A2A_SERVICE": service,
            "AGENTANYCAST_A2A_URL": endpoint,
            "AGENTANYCAST_A2A_SUBJECT": "maintainer",
            "AGENTANYCAST_WORK_IDENTITY": "user",
            "AGENTANYCAST_WORK_GRANT": grant,
            "AGENTANYCAST_WORK_WRITER": "coordinated",
            "AGENTANYCAST_WORK_AUTHORITY": str(path),
            "AGENTANYCAST_WORK_TOOLS": "start,answer",
        }
        scope = Work(
            journal,
            None,
            service=service,
            subject="maintainer",
            endpoint=endpoint,
            identity_mode="user",
            grant=grant,
        ).scope
        assignment = {
            "id": "W17",
            "delegation": "D1",
            "purpose": "compare",
            "submitted": "X",
            "revision": "a1",
            "principal": {
                "subject": "maintainer",
                "service": service,
                "tenant": "",
                "scope": scope,
            },
        }
        ticket = issue_view(
            {
                "node_id": "W17",
                "updated_at": "v1",
                "body": "private-ticket",
                "state": "open",
            },
            {
                "id": "W17",
                "revision": "v1",
                "current": True,
                "purpose": "compare",
                "target": "X",
                "decision": "rollback",
                "acceptance": "same snapshot",
                "approver": "release-owner",
            },
        )
        request = START
        if case == "C42":
            request = "Synthetic service check"
            assignment["purpose"] = ticket["purpose"] = "observe"
            ticket["endOnQuestion"] = True
        permit = {
            "binding": digest(assignment),
            "revision": "p1",
            "approved": True,
            "withdrawn": False,
            "ticket": digest(ticket),
            "input": digest({"text": request}),
            "cost": 0,
            "remaining": 2,
            "expires": policy["expires"],
            "action": "start",
        }
        for kind, data in [
            ("assignment", assignment),
            ("ticket", ticket),
            ("permit", permit),
        ]:
            write_record(path, kind, data)
        first, second = ("cli", "mcp") if engine == "python" else ("mcp", "cli")
        if case not in {"C60", "C72"}:
            first = second = "cli"
        start = await call(env, first, "start", request)
        assert start.get("continuation", {}).get("plan") == (
            "finish" if case == "C42" else "approval"
        ), start
        revision = start["revision"]
        permit.update(
            action="answer",
            revision="p2",
            remote=revision,
            cost=2,
            input=digest({"text": "isolated"}),
        )
        if case in {"C43", "C47", "C48", "C59"}:
            ticket.update(revision="v2", title="formatting ")
            if case == "C43":
                ticket["target"] = "Y"
            if case == "C47":
                ticket["current"] = False
            if case == "C48":
                permit["ticket"] = digest(ticket)
            if case == "C59":
                ticket["id"] = "other"
            write_record(path, "ticket", ticket, previous="v1")
        if case == "C44":
            permit["withdrawn"] = True
        if case == "C45":
            permit["remaining"] = 0
        if case == "C46":
            permit["approved"] = False
        write_record(path, "permit", permit, previous="p1")
        if case == "C63":
            write_record(
                path,
                "permit",
                dict(permit, revision="p3", withdrawn=True),
                previous="p2",
            )
        if case == "C64":
            env["AGENTANYCAST_A2A_SUBJECT"] = "other"
        if case == "C65":
            update(write=False)
        if case == "C66":
            update(read=False)
        if case == "C72":
            second = "mcp"
        status = await call(env, second, "status", readonly=case == "C72")
        blocked = {
            "C42": "finish",
            "C43": "superseded",
            "C44": "stop",
            "C45": "blocked",
            "C46": "approval",
            "C47": "unknown",
            "C59": "unknown",
            "C63": "stop",
        }
        if case in blocked:
            outcome = status["continuation"]["plan"]
            assert outcome == blocked[case] and status["actions"] == ["status"], status
            assert "error" in await call(env, second, "answer", "isolated", revision)
        elif case == "C64":
            assert "error" in status and "task" not in status
            outcome = "denied"
        elif case == "C66":
            assert status["kind"] == "permission" and "task" not in status
            outcome = "denied"
        elif case in {"C65", "C72"}:
            assert (
                status["actions"] == ["status"]
                and status["continuation"]["plan"] == "read"
            ), status
            outcome = "read"
        else:
            assert status["continuation"]["plan"] == "answer", status
            if case == "C67":
                write_record(
                    path,
                    "ticket",
                    dict(ticket, revision="v2", target="Y"),
                    previous="v1",
                )
            if case == "C69":
                results = await asyncio.gather(
                    *(
                        call(env, second, "answer", "isolated", revision)
                        for _ in range(2)
                    )
                )
                assert sum("error" in r for r in results) == 1
                reply = next(r for r in results if "error" not in r)
            else:
                reply = await call(
                    env,
                    second,
                    "answer",
                    "private-ticket" if case == "C62" else "isolated",
                    revision,
                )
            if case in {"C62", "C67"}:
                assert "error" in reply
                outcome = "blocked" if case == "C62" else "superseded"
                if case == "C67":
                    assert (await call(env, second, "status"))["continuation"][
                        "plan"
                    ] == outcome
            elif case == "C70":
                assert reply.get("kind") == "permission", reply
                outcome = "denied"
            elif case == "C71":
                with closing(sqlite3.connect(path)) as db:
                    assert json.loads(
                        db.execute(
                            "SELECT body FROM facts WHERE kind='permit'"
                        ).fetchone()[0]
                    )["withdrawn"]
                assert reply["continuation"]["plan"] == "stop", reply
                outcome = "stop"
            else:
                assert (
                    reply["task"]["id"] == start["task"]["id"]
                    and reply["continuation"]["plan"] == "review"
                )
                outcome = "answer"
        if engine == "python":
            with closing(sqlite3.connect(root / "owner.db")) as db:
                runs = db.execute("SELECT runs FROM ticket").fetchone()[0]
        else:
            runs = json.loads((root / "case.json").read_text())["runs"]
        if trial:
            assert trial.counts() == (int(bool(runs)), runs)
            if runs:
                receipt = json.loads(reply["task"]["artifacts"][0]["parts"][0]["text"])[
                    "execution"
                ]
                job = trial.call()["job"]
                assert receipt == {k: job[k] for k in ("ref", "id", "digest")}
            assert trial.counts() == (int(bool(runs)), runs)
        assert runs == (2 if case in {"C41", "C48", "C60", "C69", "C71"} else 0)
        assert sent == (
            ["start", "answer"]
            if case in {"C41", "C48", "C60", "C69", "C70", "C71"}
            else ["start"]
        )
        return {
            "owner": engine,
            "case": case,
            "first": first,
            "second": second,
            "plan": outcome,
            "sends": len(sent) - 1,
            "checks": runs,
            **({"externalJobs": trial.counts()[0]} if trial else {}),
        }


async def main():
    for engine in ("python", "node"):
        for number in [*range(41, 49), 59, 60, *range(62, 68), 69, 70, 71, 72]:
            case = f"C{number}"
            with tempfile.TemporaryDirectory() as folder:
                print(
                    json.dumps(
                        await exercise(Path(folder), engine, case), sort_keys=True
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    asyncio.run(main())
