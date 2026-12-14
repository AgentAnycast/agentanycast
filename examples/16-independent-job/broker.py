"""One durable service-side intent per business key. No retry on missing acknowledgement."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

CI = Path(__file__).with_name("ci.py")


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def invoke(action, key, spec):
    request = {
        "credential": os.environ["FIXTURE_CI_AUTH"],
        "action": action,
        "key": key,
    }
    if action == "submit":
        request["spec"] = spec
    proc = subprocess.run(
        [sys.executable, "-I", CI],
        cwd=os.environ["FIXTURE_CI_HOME"],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
        env={"PATH": os.environ["PATH"]},
    )
    return json.loads(proc.stdout)


def act(db, request):
    key = request["key"]
    spec = request["spec"]
    action = request["action"]
    fault = os.environ.get("FIXTURE_FAULT", "")
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS attempts(
            ref TEXT PRIMARY KEY,input TEXT,job TEXT,digest TEXT)""")
        old = db.execute("SELECT * FROM attempts WHERE ref=?", (key,)).fetchone()
        if old and old[1] != fingerprint(spec):
            return {"state": "invalid"}
        if not old:
            if action != "submit":
                return {"state": "unknown"}
            db.execute(
                "INSERT INTO attempts(ref,input) VALUES (?,?)", (key, fingerprint(spec))
            )
        elif action == "submit":
            # Even a caller repeating submit cannot emit a second external write.
            action = "lookup"
    if fault == "before-send":
        os._exit(41)
    if action not in {"submit", "lookup"}:
        return {"state": "denied"}
    rows = invoke(action, key, spec)
    if fault == "after-accept":
        os._exit(42)
    if rows is None:
        return {"state": "denied"}
    if len(rows) != 1:
        return {"state": "unknown", "matches": len(rows)}
    job = rows[0]
    if (
        not job.get("id")
        or job["ref"] != key
        or job["input"] != fingerprint(spec)
        or job["digest"] != fingerprint({k: v for k, v in job.items() if k != "digest"})
    ):
        return {"state": "invalid"}
    with db:
        updated = db.execute(
            """UPDATE attempts SET job=?,digest=? WHERE ref=?
                              AND (job IS NULL OR (job=? AND digest=?))""",
            (job["id"], job["digest"], key, job["id"], job["digest"]),
        )
        if updated.rowcount != 1:
            return {"state": "invalid"}
    if fault == "after-writeback":
        os._exit(43)
    return {"state": "recover", "job": job}


if __name__ == "__main__":
    os.umask(0o077)
    with sqlite3.connect("attempts.db") as connection:
        response = act(connection, json.load(sys.stdin))
    print(json.dumps(response))
