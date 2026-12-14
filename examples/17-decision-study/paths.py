"""Same owner and business-key lookup in every arm. Isolated disposable services."""

import hashlib
import json
import runpy
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sample = runpy.run_path(str(HERE.parent / "14-private-compatibility/compare.py"))
jobs = runpy.run_path(str(HERE.parent / "16-independent-job/exercise.py"))
KEY = sample["KEY"]
START = sample["REQUEST"]


def digest(*fields):
    return hashlib.sha256("\0".join(fields).encode()).hexdigest()


def check_head(task, grant, submissions):
    head = digest(KEY, grant, task["id"], task["contextId"])
    for payload in submissions:
        msg = payload["message"]
        mid = msg["messageId"]
        head = digest(
            head,
            mid,
            digest(mid, msg["parts"][0]["text"]),
            payload["metadata"][KEY]["questionId"],
        )
    receipt = task["metadata"][KEY]
    assert (
        receipt["grant"] == grant
        and receipt["head"] == head
        and receipt["validUntil"] > time.time()
    )
    if len(submissions) == 1:
        assert receipt["answer"] and receipt["remaining"] == 2


def run(site, t, arm, fault, root):
    profile = arm in ("thin", "work")
    work = arm in ("work", "work-native")
    grant = site.policy["grant"]
    context = uuid4().hex
    journal = root / "caller" / "original.json"

    def send(text, tid="", question=""):
        terms = {"grant": grant, "questionId": question} if profile else None
        msg = sample["message"](context, text, tid, terms)
        previous = json.loads(journal.read_text()) if journal.exists() else []
        journal.write_text(json.dumps(previous + [msg]))
        return site.rpc(
            "SendMessage",
            msg,
            token="rotated" if tid else "trial",
            denied=bool(tid and fault == "external"),
        )

    def launch():
        # Only the service process receives the CI access configuration.
        saved = site.env
        site.env = dict(
            saved,
            FIXTURE_SERVICE_HOME=str(t.service),
            FIXTURE_CI_HOME=str(t.ci),
            FIXTURE_PYTHON=sys.executable,
            FIXTURE_CI_AUTH=t.credential,
            FIXTURE_FAULT="after-accept" if fault == "external" else "",
        )
        try:
            site.launch()
        finally:
            site.env = saved

    launch()
    if fault == "absent":
        site.stop()
    if work:
        first = site.cli("start", START, token="trial")
        assert bool(first.get("error")) == (fault in {"absent", "start"}), first
    else:
        try:
            first = send(START)
        except ConnectionRefusedError:
            assert fault == "absent"
            first = None
        assert (first is None) == (fault in {"start", "absent"})
    if fault == "absent":
        launch()
        if work:
            assert "error" in site.cli("status")
        elif arm == "ticket":
            assert site.rpc("GetTask", {}, denied=True) is None
        else:
            assert not site.rpc("ListTasks", {"contextId": context})["tasks"]
        return "unknown"
    if work:
        live = site.cli("status")
        if arm == "work-native":
            assert "answer" not in live.get("actions", [])
            return "limited"
        assert live["evidence"]["link"] == "owner-receipt"
        reply = site.cli("answer", "isolated", live["revision"])
        assert bool(reply.get("error")) == (fault in {"answer", "external"})
    else:
        # Freshly read submitted association, including on loss of first reply.
        ctx = json.loads(journal.read_text())[0]["message"]["contextId"]
        if arm == "ticket":
            ref = {}
        elif first:
            ref = {"id": first["task"]["id"]}
        else:
            tasks = site.rpc("ListTasks", {"contextId": ctx})
            assert len(tasks["tasks"]) == 1 and not tasks.get("nextPageToken")
            ref = {"id": tasks["tasks"][0]["id"]}
        task = site.rpc("GetTask", ref)
        assert (
            task["contextId"] == ctx
            and task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
        )
        if profile:
            check_head(task, grant, json.loads(journal.read_text()))
        question = task["status"]["message"]["messageId"]
        reply = send("isolated", task["id"], question)
        assert (reply is None) == (fault in {"answer", "external"})
    if fault == "answer":
        site.change(write=False)
    if fault == "external":
        return "job-only"
    if work:
        done = site.cli("status")
        assert done["evidence"]["link"] == "owner-receipt"
        final = done["task"]
    else:
        final = site.rpc("GetTask", ref)
        assert final["id"] == task["id"]
        if profile:
            check_head(final, grant, json.loads(journal.read_text()))
    assert final["status"]["state"] == "TASK_STATE_COMPLETED"
    return json.loads(final["artifacts"][0]["parts"][0]["text"])["execution"]


def exercise(base, engine, arm, fault):
    owner = base / "owner"
    owner.mkdir()
    # Four digits can occur by chance in random IDs or timestamps. Keep the
    # whole-response disclosure check with a distinct, still zero-prefixed sample.
    private_sample = "000917634825"
    trial = jobs["Trial"](base, sample=private_sample)
    mode = {"thin": "receipt", "work": "receipt", "work-native": "native"}.get(arm, arm)
    site = sample["Site"](owner, engine, mode, drop=fault, sample=private_sample)
    (owner / "business.json").write_text(
        json.dumps(
            {"grant": site.policy["grant"], "key": trial.key, "spec": trial.spec}
        )
    )
    try:
        evidence = run(site, trial, arm, fault, base)
        trial.policy(write=False)
        result = trial.call()
        count, checks = trial.counts()
        if evidence in ("unknown", "limited"):
            assert result["state"] == "unknown" and (count, checks) == (0, 0)
            advice = evidence
        else:
            assert (count, checks) == (1, 2) and result["state"] == "recover"
            job = result["job"]
            if evidence == "job-only":
                # Approved original business query is an independent source.
                receipt = {k: job[k] for k in ("ref", "id", "digest")}
            else:
                receipt = evidence
            advice = jobs["api"]["assess"](
                trial.spec, trial.work, receipt, job, int(time.time())
            )
            assert advice == "rollback"
        assert site.sends == (1 if not count else 2)
        return {
            "owner": engine,
            "arm": arm,
            "fault": fault,
            "decision": advice,
            "attempted": site.sends,
            "jobs": count,
            "checks": checks,
            "accepted": site.audit()[1],
            "source": "job-only"
            if evidence == "job-only"
            else "task+job"
            if count
            else "none",
            "verifiedInput": bool(
                count and arm in ("thin", "work") and fault != "external"
            ),
        }
    finally:
        site.stop()


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    arms = ["ticket", "native", "thin", "work", "work-native"]
    for engine in ("python", "node"):
        for i, fault in enumerate(("normal", "start", "answer", "absent", "external")):
            for arm in arms[i:] + arms[:i]:
                with tempfile.TemporaryDirectory() as tmp:
                    print(
                        json.dumps(
                            exercise(Path(tmp), engine, arm, fault), sort_keys=True
                        ),
                        flush=True,
                    )
