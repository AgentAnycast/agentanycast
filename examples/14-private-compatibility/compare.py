"""Run isolated downstream compatibility trials with two standalone owners."""

import argparse
import asyncio
import http.client
import json
import os
import select
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

HERE = Path(__file__).resolve().parent
CHECK = HERE.parent / "service_check.py"
if not CHECK.exists():
    CHECK = HERE.parents[1] / "tests/roadmap/service_check.py"
CLI = Path(sys.executable).with_name("agentanycast")
KEY = "urn:agentanycast:delegation:1"
REQUEST = "Compare SDK 1.0 and 1.1 on S7"


def uid():
    return str(uuid4())


class Site:
    def __init__(self, home, engine, mode, drop="", sample="00031791"):
        self.home, self.engine = home, engine
        self.port = 0
        now = int(time.time())
        self.policy = {
            "grant": uid(),
            "mode": mode,
            "drop": drop,
            "sample": sample,
            "read": True,
            "write": True,
            "expires": now + 600,
            "retain": now + 3600,
        }
        self.change()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(home / "caller")}
        (home / "caller").mkdir()
        self.command = (
            [sys.executable, "-I", str(HERE / "owner.py")]
            if engine == "python"
            else ["node", str(HERE / "owner.mjs")]
        )
        self.proc = None
        self.sends = 0

    def change(self, **options):
        self.policy.update(options)
        (self.home / "policy.json").write_text(json.dumps(self.policy))

    def launch(self):
        self.proc = subprocess.Popen(
            self.command,
            cwd=self.home,
            env=dict(self.env, PORT=str(self.port)),
            stdout=subprocess.PIPE,
            text=True,
        )
        assert select.select([self.proc.stdout], [], [], 10)[0], (
            "owner startup timed out"
        )
        port = int(self.proc.stdout.readline())
        assert not self.port or self.port == port
        self.port = port
        self.route = "/tickets/S7" if self.policy["mode"] == "ticket" else "/a2a"
        self.url = f"http://127.0.0.1:{port}{self.route}"

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            self.proc.stdout.close()
            self.proc = None

    def audit(self):
        # Owner-only observation after the trial. The caller never uses this for association.
        if self.engine == "python":
            with closing(sqlite3.connect(self.home / "owner.db")) as db:
                row = db.execute("SELECT runs,answer FROM ticket").fetchone()
                return (row[0], 1 + int(bool(row[1]))) if row else (0, 0)
        path = self.home / "case.json"
        if not path.exists():
            return 0, 0
        state = json.loads(path.read_text())
        return state["runs"], len(state["entries"])

    def rpc(self, method, params, *, token="rotated", denied=False):
        self.sends += int(method == "SendMessage")
        with closing(
            http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        ) as c:
            mid = uid()
            c.request(
                "POST",
                self.route,
                json.dumps(
                    {"jsonrpc": "2.0", "id": mid, "method": method, "params": params}
                ),
                {
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "A2A-Version": "1.0",
                },
            )
            try:
                response = c.getresponse()
            except (http.client.RemoteDisconnected, ConnectionResetError):
                assert not denied and method == "SendMessage"
                return None
            if denied:
                assert response.status == 403
                return None
            assert response.status == 200, (response.status, method)
            data = json.load(response)
            assert data["id"] == mid
            self.private(data)
            return data["result"]

    def private(self, data):
        text = json.dumps(data)
        assert self.policy["sample"] not in text and "history" not in text

    def credentials(self, token):
        env = dict(
            self.env,
            AGENTANYCAST_A2A_URL=self.url,
            AGENTANYCAST_A2A_SERVICE="downstream",
            AGENTANYCAST_A2A_SUBJECT="maintainer",
            AGENTANYCAST_A2A_TOKEN=token,
            AGENTANYCAST_WORK_FILE=str(self.home / "caller/work.db"),
            AGENTANYCAST_WORK_WRITER="coordinated",
            AGENTANYCAST_WORK_IDENTITY="user",
        )
        if self.policy["mode"] == "receipt":
            env["AGENTANYCAST_WORK_GRANT"] = self.policy["grant"]
        return env

    def run(self, command, env, text=""):
        process = subprocess.run(
            command,
            check=False,
            cwd=self.home / "caller",
            input=text,
            env=env,
            capture_output=True,
            timeout=30,
            text=True,
        )
        assert process.returncode in (0, 1) and process.stdout, process.stderr[-500:]
        return json.loads(process.stdout), process.returncode

    def cli(self, action, text="", revision="", token="rotated"):
        self.sends += int(action in ("start", "answer"))
        args = ["--revision", revision] if revision else []
        value, code = self.run(
            [CLI, "work", action, *args], self.credentials(token), text
        )
        assert bool(code) == ("error" in value)
        self.private(value)
        return value

    async def mcp(self, action, **options):
        from mcp import StdioServerParameters
        from mcp.client import Client

        args = [
            "-I",
            "-B",
            "-m",
            "agentanycast_mcp.paired",
            "--work",
            "--allow",
            "answer",
        ]
        self.sends += int(action == "answer")
        async with Client(
            StdioServerParameters(
                command=sys.executable, args=args, env=self.credentials("rotated")
            ),
            cache=None,
            read_timeout_seconds=30,
        ) as client:
            reply = await client.call_tool("work_" + action, options)
            assert not reply.is_error, reply
            value = json.loads(reply.content[0].text)
            self.private(value)
            return value


@contextmanager
def site(engine, mode, drop="", sample="00031791"):
    with tempfile.TemporaryDirectory() as tmp:
        s = Site(Path(tmp), engine, mode, drop, sample)
        try:
            s.launch()
            yield s
        finally:
            s.stop()


def message(context, text, task="", terms=None):
    m = {
        "role": "ROLE_USER",
        "messageId": uid(),
        "contextId": context,
        "parts": [{"text": text}],
    }
    if task:
        m["taskId"] = task
    params = {"message": m}
    if terms:
        params["metadata"] = {KEY: terms}
    return params


def decide(task):
    if task["status"]["state"] != "TASK_STATE_COMPLETED":
        return "hold"
    artifacts = task.get("artifacts", [])
    if len(artifacts) != 1 or not artifacts[0].get("artifactId"):
        return "hold"
    report = json.loads(artifacts[0]["parts"][0]["text"])
    assert set(report) == {"snapshot", "environment", "checks", "uncovered"}
    assert (
        report["snapshot"] == "S7"
        and report["environment"] == "isolated"
        and report["uncovered"] == ["production"]
    )
    assert set(report["checks"]) == {"1.0", "1.1"} and report["checks"]["1.0"] == "pass"
    return {"identifier-changed": "rollback", "pass": "pass-S7"}[
        report["checks"]["1.1"]
    ]


def simple(s, arm, drop):
    # A ticket has a preassigned owner URL. The native arm retains the context
    # before sending and the task ID on acknowledgement. Both have one immutable
    # question and one approved task per owner, so a unique context is usable here.
    ctx = uid()
    first = s.rpc("SendMessage", message(ctx, REQUEST), token="trial")
    assert (first is None) == (drop == "start")
    ref = {} if arm == "ticket" else {"id": first["task"]["id"]} if first else None
    if ref is None:
        page = s.rpc("ListTasks", {"contextId": ctx, "historyLength": 0})
        assert len(page["tasks"]) == 1 and not page.get("nextPageToken")
        ref = {"id": page["tasks"][0]["id"]}
    live = s.rpc("GetTask", ref)
    assert (
        live["contextId"] == ctx
        and live["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    )
    assert live["id"] == ref.get("id", live["id"])
    reply = s.rpc("SendMessage", message(ctx, "isolated", live["id"]))
    assert (reply is None) == (drop == "answer")
    final = s.rpc("GetTask", ref)
    assert final["id"] == live["id"] and final["contextId"] == ctx
    return decide(final), "task-only" if drop else "acknowledged"


def delegated(s, arm, drop, use_mcp=False):
    first = s.cli("start", REQUEST, token="trial")
    assert ("error" in first) == (drop == "start"), first
    if arm == "work" and drop == "start":
        status = s.cli("status")
        assert "error" in status and "task" not in status
        assert s.cli("reference")["taskId"] is None
        return "hold", "unknown"
    live = asyncio.run(s.mcp("status")) if use_mcp else s.cli("status")
    if arm == "work":
        assert live["actions"] == ["status"] and "revision" not in live
        return decide(live["task"]), live["evidence"]["link"]
    assert (
        live["actions"] == ["status", "answer"] and live["evidence"]["remaining"] == 2
    ), live
    assert live["evidence"]["ownerEffect"] == "none"
    if use_mcp:
        reply = asyncio.run(s.mcp("answer", text="isolated", revision=live["revision"]))
    else:
        reply = s.cli("answer", "isolated", live["revision"])
    assert ("error" in reply) == (drop == "answer"), reply
    final = s.cli("status")
    assert final["actions"] == ["status"] and "revision" not in final
    assert (
        final["evidence"]["remaining"] == 0
        and final["evidence"]["ownerEffect"] == "recorded"
    )
    assert all(final["task"][k] == live["task"][k] for k in ("id", "contextId"))
    return decide(final["task"]), final["evidence"]["link"]


def compare(engine, arm, drop, sample):
    mode = "native" if arm == "work" else arm
    with site(engine, mode, drop, sample) as s:
        if arm in ("native", "ticket"):
            decision, link = simple(s, arm, drop)
        else:
            decision, link = delegated(
                s,
                arm,
                drop,
                use_mcp=(arm == "receipt" and not drop and sample.startswith("0")),
            )
        runs, accepted = s.audit()
        assert decision == (
            "hold"
            if arm == "work"
            else "rollback"
            if sample.startswith("0")
            else "pass-S7"
        )
        assert (
            runs == (0 if arm == "work" else 2) and s.sends == accepted == 1 + runs // 2
        )
        return {
            "owner": engine,
            "arm": arm,
            "loss": drop or "none",
            "fixture": "regression" if sample.startswith("0") else "compatible",
            "calls": s.sends,
            "accepted": accepted,
            "checks": runs,
            "decision": decision,
            "link": link,
        }


def emit(**row):
    print(json.dumps(row, sort_keys=True), flush=True)


def probe(engine):
    for step in ("start", "answer"):
        with site(engine, "receipt", step) as s:
            env = dict(
                s.env, A2A_CHECK_TOKEN="trial", A2A_CHECK_GRANT=s.policy["grant"]
            )
            r, code = s.run(
                [
                    sys.executable,
                    "-I",
                    CHECK,
                    s.url,
                    "--isolated-handoff",
                    "--with-grant",
                    "--require",
                    "handoff",
                ],
                env,
            )
            assert code == 1 and r["guidance"]["handoff"] == "unverified"
            key = "afterLostAck" if step == "start" else "afterLostReply"
            expected = "lookup-observed" if step == "start" else "matched-operation"
            assert r["guidance"][key] == expected, r
            assert s.audit() == ((0, 1) if step == "start" else (2, 2))
            emit(owner=engine, probe="lost-" + step, evidence=expected)
    for mode in ("native", "receipt"):
        with site(engine, mode) as s:
            grant = s.policy["grant"]
            env = dict(
                s.env,
                A2A_CHECK_TOKEN="trial",
                A2A_CHECK_GRANT=grant,
                A2A_CHECK_REVOKED_TOKEN="revoked",
            )
            command = [sys.executable, "-I", CHECK]
            readonly, code = s.run([*command, s.url], env)
            assert not code and s.audit() == (0, 0)
            _, missing = s.run(
                [*command, "--review", "--require", "handoff"],
                env,
                json.dumps(readonly),
            )
            assert missing == 1 and s.audit() == (0, 0)
            assert readonly["guidance"]["handoff"] == "unverified"
            flags = ["--with-grant", "--check-revocation"] if mode == "receipt" else []
            report, code = s.run([*command, s.url, "--isolated-handoff", *flags], env)
            guidance = report["guidance"]
            assert (
                guidance["read"] == "matched-task"
                and guidance["automaticRetry"] is False
            ), report
            assert not any(
                value in json.dumps(report)
                for value in (s.url, grant, "00031791", "Bearer", "Which runner")
            )
            if mode == "receipt":
                assert not code and s.audit() == (2, 2), report
                assert guidance["handoff"] == "two-turn-observed"
                assert report["checks"]["revocation"]["status"] == "observed"
                assert report["validUntil"] <= s.policy["expires"]
            else:
                assert code == 1 and s.audit() == (0, 1)
                assert (
                    report["checks"]["firstLink"]["status"] == "failed"
                    and guidance["reply"] == "original-entry-only"
                )
            # Expire the local observation without changing the live service clock.
            report["observed"] -= 1000
            report["validUntil"] -= 1000
            report["guidance"] = {"automaticRetry": True}
            reviewed, code = s.run([*command, "--review"], env, json.dumps(report))
            assert code == 1 and reviewed["guidance"]["handoff"] == "unverified"
            assert reviewed["guidance"]["automaticRetry"] is False
            emit(
                owner=engine,
                probe=mode,
                readOnlyWrites=0,
                expired="unverified",
                guidance=guidance,
            )


def guards(engine):
    with site(engine, "receipt") as s:
        grant = s.policy["grant"]
        ctx = uid()
        start = message(ctx, REQUEST, terms={"grant": grant, "questionId": ""})
        s.rpc("SendMessage", start, token="denied", denied=True)
        s.rpc("SendMessage", dict(start, tenant="different"), denied=True)
        s.rpc(
            "SendMessage",
            message(ctx, "unapproved", terms=start["metadata"][KEY]),
            denied=True,
        )
        assert s.audit() == (0, 0)
        waiting = s.rpc("SendMessage", start)["task"]
        assert s.rpc("SendMessage", start)["task"] == waiting
        wrong = message(ctx, "Synthetic service check", terms=start["metadata"][KEY])
        wrong["message"]["messageId"] = start["message"]["messageId"]
        s.rpc("SendMessage", wrong, denied=True)
        tid = waiting["id"]
        qid = waiting["status"]["message"]["messageId"]
        terms = {"grant": grant, "questionId": qid}
        for change in ({"grant": "other"}, {"questionId": uid()}):
            s.rpc(
                "SendMessage",
                message(ctx, "isolated", tid, {**terms, **change}),
                denied=True,
            )
        for text in ("production", "", "isolated\n"):
            s.rpc("SendMessage", message(ctx, text, tid, terms), denied=True)
        approved = message(ctx, "isolated", tid, terms)
        s.change(write=False)
        s.rpc("SendMessage", approved, denied=True)
        assert s.rpc("GetTask", {"id": tid})["metadata"][KEY]["answer"] is False
        assert s.audit() == (0, 1)
        s.change(write=True)
        done = s.rpc("SendMessage", approved)["task"]
        s.stop()
        s.launch()
        assert s.rpc("SendMessage", approved)["task"] == done
        s.rpc("SendMessage", message(ctx, "isolated", tid, terms), denied=True)
        s.rpc(
            "SendMessage",
            message(uid(), REQUEST, terms=start["metadata"][KEY]),
            denied=True,
        )
        assert s.audit() == (2, 2)
        s.change(read=False)
        s.rpc("GetTask", {"id": tid}, denied=True)
        s.rpc("SendMessage", approved, denied=True)
        s.change(read=True, retain=int(time.time()) - 1)
        s.rpc("GetTask", {"id": tid}, denied=True)
        emit(
            owner=engine,
            policy="restart-replay",
            accepted=2,
            checks=2,
            revoked="denied",
            purgedAccess="denied",
        )
    with site(engine, "receipt") as s:
        s.change(expires=int(time.time()) - 1)
        s.rpc(
            "SendMessage",
            message(
                uid(), REQUEST, terms={"grant": s.policy["grant"], "questionId": ""}
            ),
            denied=True,
        )
        assert s.audit() == (0, 0)
        emit(owner=engine, policy="expired", accepted=0)
    with site(engine, "receipt") as s:
        started = s.cli("start", REQUEST)
        s.change(write=False)
        frozen = s.cli("status")
        assert frozen["actions"] == ["status"] and "revision" not in frozen
        assert "error" in s.cli("answer", "isolated", started["revision"])
        if engine == "node":
            reader = HERE.parent / "read-work.mts"
            if not reader.exists():
                reader = HERE.parents[2] / "agentanycast-ts/scripts/read-work.mts"
            value, code = s.run(
                ["node", reader, sys.executable], s.credentials("rotated")
            )
            assert (
                not code
                and value["link"] == "owner-receipt"
                and value["ownerEffect"] == "none"
            )
        s.change(read=False)
        denied = s.cli("status")
        assert denied["kind"] == "permission" and "task" not in denied
        assert s.audit() == (0, 1)
        emit(owner=engine, policy="lose-write-then-read", accepted=1, checks=0)
    with site(engine, "receipt", "answer") as s:
        started = s.cli("start", REQUEST)
        assert "error" in s.cli("answer", "isolated", started["revision"])
        s.stop()
        s.launch()
        recovered = s.cli("status")
        assert (
            recovered["task"]["id"] == started["task"]["id"]
            and recovered["evidence"]["ownerEffect"] == "recorded"
        )
        assert decide(recovered["task"]) == "rollback" and s.audit() == (2, 2)
        emit(
            owner=engine,
            policy="lost-answer-restart",
            accepted=2,
            checks=2,
            decision="rollback",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", choices=["python", "node", "both"], default="both")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument(
        "--guards",
        action="store_true",
        help="Run owner, checker and policy controls only.",
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with assertions enabled")
    for engine in ("python", "node") if args.owner == "both" else (args.owner,):
        if args.guards:
            probe(engine)
            guards(engine)
            continue
        if args.quick:
            emit(**compare(engine, "receipt", "start", "00031791"))
            continue
        for sample, drop in [
            ("00031791", ""),
            ("00031791", "start"),
            ("00031791", "answer"),
            ("12345678", ""),
        ]:
            for arm in ("ticket", "native", "work", "receipt"):
                if arm == "work" and drop == "answer":
                    continue
                emit(**compare(engine, arm, drop, sample))


if __name__ == "__main__":
    main()
