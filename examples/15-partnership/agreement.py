"""Single round of negotiation between a private build owner and a release host.

Only uses local disposable samples. The two sides have different sources of evidence.
"""

import json
import runpy
import tempfile
import time
from pathlib import Path

from agentanycast.continuity import Continuity, write_record
from agentanycast.partnership import Partnership, Provider, digest

jobs = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "16-independent-job/exercise.py")
)


def run(base, *, same_snapshot, confirm):
    identity = {
        "subject": "release",
        "tenant": "project",
        "service": "build-owner",
        "trust": "fixture",
        "capability": "comparison",
    }
    requested = {
        "purpose": "release",
        "input": "digests",
        "output": "counts",
        "unit": "checks",
        "limit": 2,
        "version": "v1",
        "contact": "owner",
        "receipt": True,
    }
    now = int(time.time())
    provider = Provider(base / "offer")
    journal = base / "journal"
    caller = Partnership(journal, identity, provider.current)
    baseline = {
        "build": jobs["hash_value"]("v1"),
        "snapshot": "S7" if same_snapshot else "S6",
        "method": "decimal-roundtrip",
        "verdict": "pass",
        "validThrough": now + 600,
    }
    task = jobs["Trial"](base, sample="7", baseline=baseline)
    task.policy(maxChecks=1)
    # A real provider may decline to share a baseline. Only approved facts leave here.
    disclosed = task.access["approvedBaseline"]
    terms = dict(requested, limit=task.access["maxChecks"])
    ref = provider.publish(identity, terms, now + 360)
    preview = caller.check(ref, requested=requested)
    assert preview["state"] == "negotiate" and preview["changes"] == {"limit": [2, 1]}
    valid = (
        disclosed["method"] == task.work["method"]
        and disclosed["build"] == task.work["base"]
        and disclosed["snapshot"] in task.work["required"]
        and disclosed["verdict"] == "pass"
        and disclosed["validThrough"] > now
    )
    if not valid:
        closed = caller.check(
            ref, action="decline", requested=requested, expected=preview["review"]
        )
        assert closed["state"] == "ended" and task.counts() == (0, 0)
        return {"state": "declined", "reason": "baseline-out-of-scope", "jobs": 0}
    approved = caller.check(
        ref, action="accept", requested=requested, expected=preview["review"]
    )
    assert approved["state"] == "linked" and approved["work"] == "approval"
    principal = {k: identity[k] for k in ("subject", "tenant", "service")}
    principal["scope"] = "isolated"
    binding = {
        "identity": identity,
        "ref": ref,
        "binding": approved["binding"],
        "terms": digest(terms),
        "journal": str(journal),
        "source": str(provider.path),
    }
    delegation = {
        "principal": principal,
        "id": "W17",
        "revision": "new",
        "submitted": task.spec["target"],
        "purpose": "release",
        "delegation": "comparison",
        "partner": binding,
        "budget": {"checks": 1},
    }
    ticket = {
        "id": "W17",
        "purpose": "release",
        "decision": "publish",
        "target": task.spec["target"],
        "current": True,
        "acceptance": "S7",
        "revision": "t2",
        "approver": task.work["owner"],
    }
    path = task.caller / "authority"
    write_record(path, "assignment", delegation)
    write_record(path, "ticket", ticket)
    host = Continuity(path, principal, {"start"})
    status = {"actions": ["start"]}
    assert host.plan(status, action="start")["plan"] == "approval"
    text = json.dumps(task.spec, sort_keys=True)
    # The approver sees the exact input, destination, consequence and delta first.
    summary = {
        "recipient": identity["service"],
        "payload": json.loads(text),
        "change": preview["changes"],
        "cost": "1 check",
        "effect": "may finish after withdrawal",
    }
    if not confirm(summary):
        assert task.counts() == (0, 0)
        return {"state": "waiting-for-owner", "jobs": 0}
    write_record(
        path,
        "permit",
        {
            "revision": "once",
            "action": "start",
            "ticket": digest(ticket),
            "binding": digest(delegation),
            "approved": True,
            "withdrawn": False,
            "cost": 1,
            "remaining": 1,
            "unit": "checks",
            "expires": now + 300,
            "input": digest({"text": text}),
        },
    )
    assert host.commit(status, "start", text, lambda: task.key) == task.key
    received = task.call("submit")["job"]
    job = task.call()["job"]
    receipt = {k: received[k] for k in ("ref", "id", "digest")}
    result = jobs["api"]["assess"](task.spec, task.work, receipt, job, int(time.time()))
    assert result == "adopt" and task.counts() == (1, 1)
    assert host.plan(status, action="start")["plan"] == "unknown"
    caller.check(ref, action="end")
    provider.decide(ref, "withdraw")
    task.policy(write=False, read=False)
    assert task.call()["state"] == "denied"
    return {
        "state": result,
        "jobs": 1,
        "checks": 1,
        "pending": 0,
        "taskReaders": "none",
        "retention": "dispose at rehearsal end",
    }


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    for valid, approved in [(False, True), (True, False), (True, True)]:
        with tempfile.TemporaryDirectory() as root:

            def simulated_owner(review, allowed=approved):
                assert review["recipient"] == "build-owner" and review["change"] == {
                    "limit": [2, 1]
                }
                return allowed

            print(
                json.dumps(
                    run(Path(root), same_snapshot=valid, confirm=simulated_owner),
                    sort_keys=True,
                )
            )
