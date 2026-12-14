"""Business-specific adoption checks. Reports advice, never writes a deployment."""

import hashlib
import json
from pathlib import Path


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def assess(spec, work, receipt, job, now):
    if (
        not job
        or not receipt
        or job.get("ref") != receipt.get("ref")
        or job.get("id") != receipt.get("id")
        or not job.get("id")
        or job.get("builder") != work["builder"]
        or job.get("input") != fingerprint(spec)
        or job.get("digest") != receipt.get("digest")
        or job.get("digest")
        != fingerprint({k: v for k, v in job.items() if k != "digest"})
        or job.get("target") != spec["target"]
        or job.get("snapshot") != spec["snapshot"]
        or job.get("method") != spec["method"]
    ):
        return "invalid"
    if work["target"] != spec["target"] or work["base"] != spec["base"]:
        return "superseded"
    if type(job.get("finished")) is not int or job["finished"] > now:
        return "invalid"
    if now - job["finished"] >= work["ttl"]:
        return "recheck"
    if set(work["required"]) != {job["snapshot"]} or job["method"] != work["method"]:
        return "insufficient"
    baseline = job.get("baseline")
    checks = job["checks"]
    if baseline:
        if baseline != spec.get("baseline") or baseline != work.get("baseline"):
            return "invalid"
        if baseline["validThrough"] <= now:
            return "recheck"
        if (
            baseline["build"] != spec["base"]
            or baseline["method"] != spec["method"]
            or baseline["snapshot"] != spec["snapshot"]
            or baseline["verdict"] != "pass"
        ):
            return "insufficient"
    elif checks.get("base") != "pass":
        return "insufficient"
    return {"pass": "adopt", "identifier-changed": "rollback"}.get(
        checks.get("candidate"), "invalid"
    )


def decide(directory, work, receipt, advice, *, actor, outcome, reason):
    """Keep a revision-specific decision in the caller's workspace."""
    if actor != work["owner"] or outcome not in {
        "use",
        "decline",
        "defer",
        "request-evidence",
    }:
        raise ValueError("Not an authorized decision")
    if outcome == "use" and advice not in {"adopt", "rollback"}:
        raise ValueError("Insufficient evidence")
    record = {
        "revision": work["revision"],
        "target": work["target"],
        "receipt": receipt,
        "advice": advice,
        "actor": actor,
        "outcome": outcome,
        "reason": reason,
    }
    with (Path(directory) / fingerprint(work)).open("x") as output:
        json.dump(record, output, sort_keys=True)
