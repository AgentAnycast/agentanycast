"""A second, read-only application. No raw lock or package name crosses the boundary."""

import json
import runpy
import tempfile
import time
from pathlib import Path

from agentanycast.continuity import Continuity, write_record
from agentanycast.partnership import Partnership, Provider, digest

HERE = Path(__file__).resolve().parent
DIST = HERE.parents[2] / "dist"
release = runpy.run_path(str(HERE.parent / "11-release-knowledge/release_knowledge.py"))
LOCKS = [
    (
        DIST / "agentanycast-preview-macos-arm64-py314/requirements.txt",
        "a51082290777484e6682c958d5b68f688643ef85f3e6ec81647985afffe809df",
    ),
    (
        DIST / "agentanycast-preview-linux-amd64-py312/requirements.txt",
        "5bc21fc66c3da8edbc2d384c8bddeb488918b380a78527609a316965db5370e0",
    ),
]


def assess(status, report, expected):
    if status["plan"] != "review":
        return status["plan"]
    if not report or report["scope"] != "counts":
        return "blocked"
    if set(report) != {"scope", "counts", "lockSha256", "common", "samePinsAndHashes"}:
        return "blocked"
    if report["lockSha256"] != expected:
        return "superseded"
    if any(type(v) is not int or v < 0 for v in report["counts"].values()):
        return "invalid"
    return "adopt"


def exercise(root):
    owner = release["ReleaseKnowledge"](*LOCKS)
    identities = {
        "service": "locks",
        "subject": "maintainer",
        "tenant": "org",
        "trust": "release",
        "capability": "differences",
    }
    terms = {
        "input": "pair",
        "output": "counts",
        "unit": "query",
        "limit": 1,
        "receipt": True,
        "purpose": "select-lock",
        "contact": "build",
        "version": "v1",
    }
    provider = Provider(root / "provider")
    ref = provider.publish(identities, terms, int(time.time()) + 120)
    journal = root / "consumer"
    caller = Partnership(journal, identities, provider.current)
    binding = caller.check(ref, action="accept", expected=caller.check(ref)["review"])[
        "binding"
    ]
    relation = {
        "identity": identities,
        "ref": ref,
        "binding": binding,
        "terms": digest(terms),
        "journal": str(journal),
        "source": str(provider.path),
    }
    principal = {
        "subject": "maintainer",
        "tenant": "org",
        "service": "locks",
        "scope": "local",
    }
    assignment = {
        "id": "release",
        "submitted": owner.snapshot,
        "purpose": "select-lock",
        "delegation": "query",
        "revision": "q1",
        "principal": principal,
        "partner": relation,
    }
    work = {
        "id": "release",
        "target": owner.snapshot,
        "purpose": "select-lock",
        "decision": "reuse-lock",
        "acceptance": "pins-and-hashes",
        "approver": "maintainer",
        "revision": "t1",
        "current": True,
    }
    permit = {
        "binding": digest(assignment),
        "action": "answer",
        "input": digest({"text": "counts"}),
        "approved": True,
        "withdrawn": False,
        "expires": int(time.time()) + 120,
        "unit": "query",
        "cost": 1,
        "remaining": 1,
        "ticket": digest(work),
        "revision": "p1",
        "remote": "question1",
    }
    path = root / "facts"
    for kind, value in [
        ("assignment", assignment),
        ("ticket", work),
        ("permit", permit),
    ]:
        write_record(path, kind, value)
    stage = {
        "actions": ["answer"],
        "revision": "question1",
        "task": {"status": {"state": "TASK_STATE_INPUT_REQUIRED"}},
    }
    assert (
        Continuity(path, principal, {"answer"}).plan(stage, text="counts")["plan"]
        == "answer"
    )
    report = owner.report("counts")
    final = {
        "actions": ["status"],
        "task": {"status": {"state": "TASK_STATE_COMPLETED"}},
    }

    def read():
        return Continuity(path, principal, set()).project(final)["continuation"]

    expected = [item[1] for item in LOCKS]
    assert assess(read(), report, expected) == "adopt"
    print(
        json.dumps(
            {"case": "C83", "state": "adopt", "counts": report["counts"]},
            sort_keys=True,
        )
    )
    assert owner.report("differences") is None and owner.report("logs") is None
    assert (
        Continuity(path, principal, {"answer"}).plan(stage, text="logs")["plan"]
        == "blocked"
    )
    assert assess(read(), None, expected) == "blocked"
    print(json.dumps({"case": "C85", "state": "blocked", "alternative": "counts"}))
    changed = release["ReleaseKnowledge"](*reversed(LOCKS))
    write_record(
        path,
        "ticket",
        dict(work, revision="t2", target=changed.snapshot),
        previous="t1",
    )
    assert assess(read(), report, expected) == "superseded"
    print(json.dumps({"case": "C84", "state": "superseded"}))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    with tempfile.TemporaryDirectory() as directory:
        exercise(Path(directory))
