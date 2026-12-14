"""Open a synthetic ticket after the previous assistant exits. No real agents or CI."""

import asyncio
import json
import os
import runpy
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from agentanycast.continuity import write_record
from agentanycast.partnership import digest
from agentanycast.work import Work

suite = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "tests/roadmap/intent_handoff.py")
)
call = suite["call"]


async def demo(base):
    owner = base / "owner"
    owner.mkdir()
    grant = uuid4().hex
    now = int(time.time())
    (owner / "policy.json").write_text(
        json.dumps(
            {
                "grant": grant,
                "mode": "receipt",
                "sample": "00031791",
                "expires": now + 600,
                "retain": now + 900,
                "read": True,
                "write": True,
            }
        )
    )
    with suite["downstream"](owner, "python", {}) as port:
        url = f"http://127.0.0.1:{port}/a2a"
        journal = base / "work"
        facts = base / "facts"
        env = {
            "HOME": str(base),
            "PATH": os.environ["PATH"],
            "AGENTANYCAST_A2A_SERVICE": "downstream",
            "AGENTANYCAST_A2A_SUBJECT": "maintainer",
            "AGENTANYCAST_A2A_URL": url,
            "AGENTANYCAST_WORK_AUTHORITY": str(facts),
            "AGENTANYCAST_WORK_FILE": str(journal),
            "AGENTANYCAST_WORK_GRANT": grant,
            "AGENTANYCAST_WORK_IDENTITY": "user",
            "AGENTANYCAST_WORK_WRITER": "coordinated",
            "AGENTANYCAST_WORK_TOOLS": "start,answer",
        }
        scope = Work(
            journal,
            None,
            service="downstream",
            subject="maintainer",
            endpoint=url,
            identity_mode="user",
            grant=grant,
        ).scope
        assignment = {
            "id": "W17",
            "delegation": "D1",
            "submitted": "X",
            "purpose": "Compatibility check",
            "revision": "d1",
            "budget": {"checks": 2},
            "principal": {
                "subject": "maintainer",
                "service": "downstream",
                "tenant": "",
                "scope": scope,
            },
        }
        ticket = {
            "id": "W17",
            "purpose": "Compatibility check",
            "decision": "Should we roll back the SDK?",
            "target": "X",
            "acceptance": "Compare two versions on S7 only",
            "revision": "v1",
            "current": True,
            "approver": "the release owner",
            "deadline": now + 600,
        }
        permit = {
            "action": "start",
            "approved": True,
            "withdrawn": False,
            "binding": digest(assignment),
            "ticket": digest(ticket),
            "expires": now + 300,
            "cost": 0,
            "remaining": 2,
            "input": digest({"text": suite["START"]}),
            "revision": "a1",
        }
        for kind, record in [
            ("ticket", ticket),
            ("assignment", assignment),
            ("permit", permit),
        ]:
            write_record(facts, kind, record)
        start = await call(env, "cli", "start", suite["START"])
        permit.update(
            action="answer",
            remote=start["revision"],
            revision="a2",
            cost=2,
            input=digest({"text": "isolated"}),
        )
        write_record(facts, "permit", permit, previous="a1")
        print(
            "The first assistant has closed. The next assistant opens the same workspace without the original chat."
        )
        for changed in (False, True):
            if changed:
                write_record(
                    facts,
                    "ticket",
                    dict(ticket, target="Y", revision="v2"),
                    previous="v1",
                )
            status = await call(env, "mcp", "status")
            facts_now = status["continuation"]
            assert facts_now["plan"] == ("superseded" if changed else "answer")
            print(
                f"{facts_now['work']} · {facts_now['revision']} · {facts_now['decision']} "
                f"Current build {facts_now['target']}. The service is still waiting for an environment for {facts_now['original']}."
            )
            if "answer" in status["actions"]:
                print(
                    f"May answer isolated. Check limit {facts_now['remaining']}. Preview only."
                )
            else:
                print(
                    f"Keep the original delegation. Hold the reply. Ask {facts_now['by']} whether to request a new check."
                )
        assert start["task"]["id"] == status["task"]["id"]


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(demo(Path(tmp)))
