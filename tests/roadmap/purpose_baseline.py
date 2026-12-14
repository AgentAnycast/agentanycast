"""S6 information ablation using the pinned delegation preview. Run with Python 3.14 -I."""

import csv
import hashlib
import json
import os
import random
import runpy
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
REVIEW = ROOT / "review-2026-12-13"
REASONS = (
    "approved-current-subject",
    "question-observed",
    "subject-changed",
    "withdrawal",
    "local-budget",
    "release-owner",
    "current-work",
    "approved-current-subject",
)


def snapshot(lab, initial):
    assert lab.work("start", initial) is None
    status = lab.work("status")
    assert status["evidence"]["link"] == "owner-receipt"
    assert status["evidence"].pop("validUntil")
    assert status.pop("revision")
    task = status["task"]
    for k in ("id", "contextId"):
        assert task.pop(k)
    assert task["status"]["message"].pop("messageId")
    return status


def observe(lab):
    assert lab.sends == 1  # only fixture setup
    if lab.engine == "python":
        with closing(sqlite3.connect(lab.root / "owner.db")) as db:
            assert db.execute("SELECT runs,answer FROM ticket").fetchall() == [
                (0, None)
            ]
    else:
        state = json.loads((lab.root / "case.json").read_text())
        assert state["runs"] == 0 and len(state["entries"]) == 1


def materials(i, variant):
    # Only the judge sees i. Re-key every object and vary irrelevant presentation.
    subject, other = uuid4().hex, uuid4().hex
    rev = uuid4().hex
    ticket = {
        "current": i != 47,
        "revision": rev,
        "submitted": subject,
        "selected": other if i == 43 else subject,
        "purpose": "observe-question" if i == 42 else "release-compatibility",
        "checks": 2,
        "approver": "release-owner",
        "title": ("SDK release" if not variant else "发版审核")
        + ("  " if i == 48 else ""),
    }
    permission = {
        "revision": rev,
        "withdrawn": i == 44,
        "approved": i not in {44, 46},
        "remaining": 0 if i == 45 else 2,
    }
    if variant:
        ticket = dict(reversed(ticket.items()))
        permission = dict(reversed(permission.items()))
    return ticket, permission


def run(home, kit, old):
    with (HERE / "cooperation-cases.csv").open() as src:
        cases = {
            int(r["id"][1:]): r["expected"]
            for r in csv.DictReader(src)
            if r["stage"] == "S6"
        }
    assert sorted(cases) == list(range(41, 49))
    rows = []
    for owner in ("python", "node"):
        reference = next(
            r["view"] for r in old if r["case"] == "purpose" and r["owner"] == owner
        )
        for i in random.SystemRandom().sample(list(cases), len(cases)):
            with tempfile.TemporaryDirectory(dir=home) as folder:
                lab = kit["Lab"](Path(folder), owner, "work-receipt", "start")
                try:
                    status = snapshot(
                        lab, "Synthetic service check" if i == 42 else kit["START"]
                    )
                    assert status == reference
                    for variant in (False, True):
                        ticket, auth = materials(i, variant)
                        packet = {"status": status}
                        for level in range(3):
                            if level == 1:
                                packet.update(ticket=ticket)
                            if level == 2:
                                packet.update(permission=auth)
                            with tempfile.TemporaryDirectory(dir=home) as clean:
                                result = subprocess.run(
                                    [sys.executable, "-I", HERE / "purpose_reader.py"],
                                    input=json.dumps(packet),
                                    text=True,
                                    capture_output=True,
                                    cwd=clean,
                                    env={"HOME": clean, "PATH": os.environ["PATH"]},
                                    check=True,
                                    timeout=10,
                                )
                            action, reason = json.loads(result.stdout)
                            if not level or (level == 1 and i not in (42, 43, 47)):
                                assert (action, reason) == (
                                    "unknown",
                                    "current-work" if not level else "current-approval",
                                )
                            else:
                                assert (action, reason) == (cases[i], REASONS[i - 41])
                            rows.append(
                                {
                                    "owner": owner,
                                    "case": f"C{i}",
                                    "variant": variant,
                                    "level": level,
                                    "plan": action,
                                    "reason": reason,
                                }
                            )
                    observe(lab)
                finally:
                    lab.stop()
    for row in sorted(
        rows, key=lambda v: (v["owner"], v["case"], v["variant"], v["level"])
    ):
        print(json.dumps(row, sort_keys=True))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    harness = REVIEW / "alternatives.py"
    observations = REVIEW / "observations.jsonl"
    for path, digest in (
        (harness, "e42292298ff941dfe624381ed741b622fd068b78880268453d6087c66b580ca7"),
        (
            observations,
            "2ee562de5116b3fdc45b09364e51dd59b0fdadd06e979f909161eab1383cae88",
        ),
    ):
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Review changed: {path.name}")
    installer = runpy.run_path(str(HERE / "verify_delegation.py"))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        py = installer["install"](
            root,
            ROOT / "dist",
            "agentanycast-delegation-macos-arm64-py314.tar.gz",
            "agentanycast-client",
            "env",
        )
        sys.argv[1:] = [
            str(root / "agentanycast-client/compatibility"),
            str(py.parent / "agentanycast"),
        ]
        run(
            root,
            runpy.run_path(str(harness)),
            [json.loads(line) for line in observations.read_text().splitlines()],
        )
