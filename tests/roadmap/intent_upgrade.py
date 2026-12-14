"""Cross-version and rollback tests. Both interpreted installations are disposable."""

import asyncio
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from agentanycast.continuity import freeze_restore, write_record
from agentanycast.partnership import Partnership, Provider, digest
from agentanycast.work import Work

HERE = Path(__file__).resolve().parent
suite = runpy.run_path(str(HERE / "intent_handoff.py"))
legacy = Path(sys.argv[1]).resolve()
old = legacy / "env/bin/agentanycast"
ts = HERE.parents[2] / "agentanycast-ts/scripts/read-work.mts"


def invoke(cmd, env, text="", deny=False):
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        input=text,
        cwd=env["HOME"],
        env=env,
        check=False,
        timeout=60,
    )
    assert proc.returncode == int(deny), (proc.stdout, proc.stderr)
    return json.loads(proc.stdout)


def run(base, engine, previous):
    service = base / "service"
    service.mkdir()
    policy = {
        "grant": uuid4().hex,
        "mode": "receipt",
        "read": True,
        "write": True,
        "expires": int(time.time()) + 600,
        "retain": int(time.time()) + 700,
        "sample": "0011",
    }
    (service / "policy.json").write_text(json.dumps(policy))
    if previous:
        suite["downstream"].__wrapped__.__globals__["OWNER"] = (
            legacy / "agentanycast-client/compatibility"
        )
    sent = []
    with (
        suite["downstream"](service, engine, {}) as port,
        suite["crossing"](port, sent, lambda: None, lambda: None) as url,
    ):
        journal = base / "work"
        authority = base / "authority"
        env = {
            "HOME": str(base),
            "PATH": os.environ["PATH"],
            "AGENTANYCAST_WORK_FILE": str(journal),
            "AGENTANYCAST_A2A_SERVICE": "partner",
            "AGENTANYCAST_A2A_URL": url,
            "AGENTANYCAST_A2A_SUBJECT": "maintainer",
            "AGENTANYCAST_WORK_IDENTITY": "user",
            "AGENTANYCAST_WORK_GRANT": policy["grant"],
            "AGENTANYCAST_WORK_WRITER": "coordinated",
            "AGENTANYCAST_A2A_TOKEN": "trial",
        }
        if not previous:
            start = invoke([old, "work", "start"], env, suite["START"])
            live = asyncio.run(suite["call"](env, "cli", "status"))
            assert (
                start["task"]["id"] == live["task"]["id"] and "continuation" not in live
            )
            after = invoke([old, "work", "status"], env)
            assert after["task"]["id"] == start["task"]["id"] and sent == ["start"]
            return "legacy-readable"
        scope = Work(
            journal,
            None,
            service="partner",
            subject="maintainer",
            identity_mode="user",
            endpoint=url,
            grant=policy["grant"],
        ).scope
        principal = {
            "subject": "maintainer",
            "service": "partner",
            "scope": scope,
            "tenant": "",
        }
        assignment = {
            "id": "w",
            "delegation": "D1",
            "purpose": "release",
            "submitted": "X",
            "revision": "v1",
            "principal": principal,
        }
        ticket = {
            "id": "w",
            "purpose": "release",
            "revision": "t1",
            "target": "X",
            "current": True,
            "decision": "publish",
            "approver": "maintainer",
            "acceptance": "compare",
        }
        permit = {
            "action": "start",
            "approved": True,
            "withdrawn": False,
            "binding": digest(assignment),
            "input": digest({"text": suite["START"]}),
            "ticket": digest(ticket),
            "cost": 0,
            "remaining": 2,
            "revision": "p1",
            "expires": policy["expires"],
        }
        env["AGENTANYCAST_WORK_AUTHORITY"] = str(authority)
        env["AGENTANYCAST_WORK_TOOLS"] = "start,answer"
        for kind, item in [
            ("ticket", ticket),
            ("permit", permit),
            ("assignment", assignment),
        ]:
            write_record(authority, kind, item)
        start = asyncio.run(suite["call"](env, "cli", "start", suite["START"]))
        rev = start["revision"]
        permit.update(
            action="answer",
            remote=rev,
            cost=2,
            input=digest({"text": "isolated"}),
            revision="p2",
        )
        write_record(authority, "permit", permit, previous="p1")
        env["AGENTANYCAST_A2A_TOKEN"] = "rotated"
        assert invoke(["node", ts, sys.executable], env)["plan"] == "read"
        for action in ("status", "answer"):
            args = ["--revision", rev] if action == "answer" else []
            denied = invoke(
                [old, "work", action, *args], env, "isolated" if args else "", deny=True
            )
            assert "scope" in denied["error"].lower() and "task" not in denied
        assert sent == ["start"]
        for source in [authority, journal]:
            shutil.copy2(source, source.with_suffix(".backup"))
        complete = asyncio.run(suite["call"](env, "cli", "answer", "isolated", rev))
        assert complete["continuation"]["plan"] == "review"
        for source in [authority, journal]:
            shutil.copy2(source.with_suffix(".backup"), source)
        freeze_restore(authority)
        # Newer remote history can itself invalidate the old Work association.
        result = asyncio.run(suite["call"](env, "cli", "status"))
        assert "error" in result or result["continuation"]["plan"] == "unknown"
        result = asyncio.run(suite["call"](env, "cli", "answer", "isolated", rev))
        assert "error" in result and sent == ["start", "answer"]
        return "intent-blocks-downgrade"


def retired(root):
    owner = Provider(root / "source")
    ids = {
        "subject": "u",
        "service": "s",
        "tenant": "t",
        "trust": "ca",
        "capability": "lookup",
    }
    terms = {
        "purpose": "read",
        "unit": "query",
        "input": "key",
        "output": "count",
        "contact": "admin",
        "version": "v1",
        "receipt": True,
        "limit": 1,
    }
    ref = owner.publish(ids, terms, int(time.time()) + 300)
    journal = root / "local"
    p = Partnership(journal, ids, owner.current)
    ack = p.check(ref, action="accept", expected=p.check(ref)["review"])
    assert ack["state"] == "linked"
    shutil.copy2(journal, root / "old")
    assert p.check(ref, action="end")["state"] == "ended"
    owner.decide(ref, "withdraw")
    for path in (root / "old", root / "new", journal):
        cfg = root / "caller.json"
        cfg.write_text(
            json.dumps(
                {
                    "role": "caller",
                    "identity": ids,
                    "source": str(owner.path),
                    "journal": str(path),
                }
            )
        )
        cfg.chmod(0o600)
        response = invoke(
            [
                Path(sys.executable).with_name("agentanycast"),
                "partner",
                "accept",
                "--ref",
                ref,
                "--review",
                ack["review"],
            ],
            {
                "PATH": os.environ["PATH"],
                "HOME": str(root),
                "AGENTANYCAST_PARTNER_CONFIG": str(cfg),
            },
        )
        assert response == {"state": "denied"}


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    for prior in (False, True):
        for implementation in ("python", "node"):
            with tempfile.TemporaryDirectory() as tmp:
                print(
                    json.dumps(
                        {
                            "engine": implementation,
                            "oldService": prior,
                            "result": run(Path(tmp), implementation, prior),
                        }
                    )
                )
    with tempfile.TemporaryDirectory() as tmp:
        retired(Path(tmp))
        print(
            json.dumps(
                {
                    "case": "C88",
                    "stale": "denied",
                    "fresh": "denied",
                    "terminated": "denied",
                }
            )
        )
