"""Small independent CI. One configured project. Only uses its own private directory."""

import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from uuid import uuid4


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def approved(data):
    if not data:
        raise ValueError("unavailable")


def execute(db, policy, msg):
    # No client paths or command strings. Fixed test on owner-controlled inputs.
    approved(msg["credential"] == policy["credential"] and policy["read"] is True)
    key = msg["key"]
    approved(isinstance(key, str) and 0 < len(key) <= 128)
    rows = db.execute("SELECT body FROM jobs WHERE ref=?", (key,)).fetchall()
    if msg["action"] == "lookup":
        if policy["mode"] == "opaque" or not policy["visible"]:
            return []
        return [json.loads(r[0]) for r in rows]
    approved(msg["action"] == "submit" and policy["write"] is True)
    spec = msg["spec"]
    approved(spec == policy["allowed"])
    if rows and policy["mode"] == "unique":
        original = json.loads(rows[0][0])
        approved(original["input"] == fingerprint(spec))
        return [original]
    sample = policy["privateSample"]
    approved(
        isinstance(sample, str)
        and sample.isascii()
        and sample.isdigit()
        and len(sample) <= 12
    )
    now = int(time.time())
    prior = spec.get("baseline")
    if prior:
        approved(
            prior == policy["approvedBaseline"]
            and prior["validThrough"] > now
            and prior["snapshot"] == spec["snapshot"]
            and prior["method"] == spec["method"]
            and prior["build"] == spec["base"]
            and prior["verdict"] == "pass"
        )
    checks = {
        "candidate": "pass" if str(int(sample)) == sample else "identifier-changed"
    }
    if not prior:
        checks["base"] = "pass" if str(sample) == sample else "error"
    approved(len(checks) <= policy["maxChecks"])
    result = {
        "ref": key,
        "id": uuid4().hex,
        "builder": policy["builder"],
        "input": fingerprint(spec),
        "target": spec["target"],
        "snapshot": spec["snapshot"],
        "method": spec["method"],
        "finished": now,
        "checks": checks,
        "baseline": prior,
    }
    result["digest"] = fingerprint(result)
    db.execute("INSERT INTO jobs VALUES(?,?,?)", (key, len(checks), json.dumps(result)))
    return [result]


def main():
    os.umask(0o077)
    request = json.load(sys.stdin)
    try:
        with sqlite3.connect("jobs.db") as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS jobs(ref TEXT, checks INTEGER, body TEXT)"
            )
            db.execute("BEGIN IMMEDIATE")
            result = execute(db, json.loads(Path("access.json").read_text()), request)
        print(json.dumps(result))
    except (ValueError, TypeError, KeyError):
        print("null")


if __name__ == "__main__":
    main()
