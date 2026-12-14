"""Run isolated job experiments from the caller, with a separate observation oracle."""

import json
import os
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

HERE = Path(__file__).resolve().parent
api = runpy.run_path(str(HERE / "assessment.py"))
hash_value = api["fingerprint"]


class Trial:
    def __init__(self, root, *, mode="unique", sample="0009", baseline=None):
        self.caller = root / "caller"
        self.service = root / "service"
        self.ci = root / "ci"
        for folder in (self.caller, self.service, self.ci):
            folder.mkdir(mode=0o700)
        self.key = uuid4().hex
        self.spec = {
            "base": hash_value("v1"),
            "target": hash_value("v2"),
            "snapshot": "S7",
            "method": "decimal-roundtrip",
        }
        if baseline:
            self.spec["baseline"] = baseline
        self.work = dict(
            self.spec,
            required=["S7"],
            ttl=600,
            revision="v1",
            builder="private-ci",
            owner="release-owner",
        )
        self.credential = uuid4().hex
        self.access = {
            "credential": self.credential,
            "read": True,
            "write": True,
            "visible": True,
            "mode": mode,
            "privateSample": sample,
            "allowed": self.spec,
            "builder": "private-ci",
            "maxChecks": 2,
            "approvedBaseline": baseline,
        }
        self.policy()
        (self.caller / "ticket.json").write_text(json.dumps(self.work))

    def policy(self, **changes):
        self.access.update(changes)
        (self.ci / "access.json").write_text(json.dumps(self.access))

    def call(self, action="lookup", fault="", **override):
        request = {"key": self.key, "spec": self.spec, "action": action}
        request.update(override)
        proc = subprocess.run(
            [sys.executable, "-I", HERE / "broker.py"],
            cwd=self.service,
            input=json.dumps(request),
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
            env={
                "PATH": os.environ["PATH"],
                "FIXTURE_FAULT": fault,
                "FIXTURE_CI_AUTH": self.credential,
                "FIXTURE_CI_HOME": str(self.ci),
            },
        )
        if fault:
            expected = {"before-send": 41, "after-accept": 42, "after-writeback": 43}[
                fault
            ]
            assert proc.returncode == expected and not proc.stdout, proc.stderr
            return None
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    def delayed(self):
        # Only the harness delivers a previously queued request. The recovering
        # service never issues a second submission.
        proc = subprocess.run(
            [sys.executable, "-I", HERE / "ci.py"],
            cwd=self.ci,
            input=json.dumps(
                {
                    "action": "submit",
                    "credential": self.credential,
                    "key": self.key,
                    "spec": self.spec,
                }
            ),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        assert len(json.loads(proc.stdout)) == 1

    def counts(self):
        if not (self.ci / "jobs.db").exists():
            return (0, 0)
        with closing(
            sqlite3.connect((self.ci / "jobs.db").as_uri() + "?mode=ro", uri=True)
        ) as db:
            return db.execute(
                "SELECT count(*),coalesce(sum(checks),0) FROM jobs"
            ).fetchone()


def run(trial, name):
    actions = []
    if name in {"late", "never"}:
        trial.call("submit", "before-send")
        assert trial.counts() == (0, 0)
        for _ in range(2):
            assert trial.call()["state"] == "unknown"
        if name == "late":
            trial.delayed()
    else:
        trial.call("submit", "after-writeback" if name == "restart" else "after-accept")
        if name == "ambiguous":
            trial.delayed()
    before = trial.counts()
    trial.policy(write=False, read=name != "read-lost", visible=name != "delayed-index")
    observation = trial.call()
    actions.append(observation["state"])
    if name == "delayed-index":
        trial.policy(visible=True)
        actions.append(trial.call()["state"])
    assert trial.counts() == before
    assert actions == {
        "never": ["unknown"],
        "C75": ["unknown"],
        "ambiguous": ["unknown"],
        "read-lost": ["denied"],
        "delayed-index": ["unknown", "recover"],
    }.get(name, ["recover"]), actions
    assert before == ({"never": (0, 0), "ambiguous": (2, 4)}.get(name, (1, 2)))
    if actions == ["recover"]:
        assert observation["job"]["input"] == hash_value(trial.spec)
        assert trial.call()["job"] == observation["job"]
        assert (
            trial.call(spec=dict(trial.spec, target="different"))["state"] == "invalid"
        )
    return {
        "name": name,
        "mode": trial.access["mode"],
        "states": actions,
        "jobs": before[0],
        "checks": before[1],
    }


def judge(t, name):
    outcome = t.call("submit")
    if name in {"stale-base", "other-base"}:
        assert outcome == {"state": "denied"} and t.counts() == (0, 0)
        return {"name": name, "checks": 0, "state": "denied"}
    result = outcome["job"]
    receipt = {k: result[k] for k in ("ref", "digest", "id")}
    assert t.counts() == (1, 1 if name == "reuse" else 2)
    t.policy(write=False)
    now = int(time.time())
    work = json.loads((t.caller / "ticket.json").read_text())
    if name == "C78":
        work.update(target=hash_value("new"), revision="v2")
    if name == "C79":
        now += 601
    if name == "C80":
        work["required"].append("production")
    if name == "C82":
        receipt["digest"] = "wrong"
    # Fresh business read rather than reusing the service acknowledgement.
    job = t.call()["job"]
    advice = api["assess"](t.spec, work, receipt, job, now)
    assert (
        advice
        == {
            "C77": "adopt",
            "C78": "superseded",
            "C79": "recheck",
            "C80": "insufficient",
            "C81": "rollback",
            "C82": "invalid",
            "reuse": "adopt",
        }[name]
    )
    choice = {
        "adopt": "use",
        "rollback": "use",
        "insufficient": "request-evidence",
        "recheck": "defer",
    }.get(advice, "decline")
    api["decide"](
        t.caller,
        work,
        receipt,
        advice,
        actor=work["owner"],
        outcome=choice,
        reason="controlled",
    )
    saved = t.caller / hash_value(work)
    history = saved.read_bytes()
    assert json.loads(history)["outcome"] == choice
    assert api["assess"](
        t.spec, dict(work, target=hash_value("other")), receipt, job, now
    ) in {"superseded", "invalid"}
    assert saved.read_bytes() == history
    assert t.counts() == (1, 1 if name == "reuse" else 2)
    return {"name": name, "state": advice, "checks": t.counts()[1], "decision": choice}


def main():
    for name in (
        "C73",
        "never",
        "late",
        "delayed-index",
        "C75",
        "C76",
        "restart",
        "ambiguous",
        "read-lost",
    ):
        mode = {"ambiguous": "query", "C75": "opaque", "C76": "query"}.get(
            name, "unique"
        )
        with tempfile.TemporaryDirectory() as root:
            row = run(Trial(Path(root), mode=mode), name)
            if name in {"late", "never", "delayed-index"}:
                row["case"] = "C74"
            print(json.dumps(row, sort_keys=True))
    for name in (
        "C77",
        "C78",
        "C79",
        "C80",
        "C81",
        "C82",
        "reuse",
        "stale-base",
        "other-base",
    ):
        prior = None
        if name in {"reuse", "stale-base", "other-base"}:
            prior = {
                "build": hash_value("v1"),
                "snapshot": "S6" if name == "other-base" else "S7",
                "method": "decimal-roundtrip",
                "verdict": "pass",
                "validThrough": int(time.time())
                + (-1 if name == "stale-base" else 600),
            }
        with tempfile.TemporaryDirectory() as root:
            t = Trial(
                Path(root), sample="0007" if name == "C81" else "7", baseline=prior
            )
            print(json.dumps(judge(t, name), sort_keys=True))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    main()
