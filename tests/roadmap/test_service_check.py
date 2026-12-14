"""Checker boundaries on an isolated transport, including the short-history counterexample."""

import json
import unittest
from unittest.mock import patch

from a2a.types import a2a_pb2 as pb
from google.protobuf.json_format import ParseDict

# isort: split
from service_check import Failure, expire, probe


class Handoff(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.sent = []
        self.cap = 50
        self.drop = 0
        self.fail = ""
        self.url = "http://127.0.0.1:8181"
        hook = patch("service_check.rpc", self.rpc)
        hook.start()
        self.addCleanup(hook.stop)

    async def rpc(self, url, token, method, params, kind):
        self.calls.append(method)
        if method == self.fail:
            raise Failure("authorization")
        if method == "SendMessage":
            self.sent.append(params["message"])
            if len(self.sent) == self.drop:
                raise TimeoutError
        if not self.sent:
            return pb.ListTasksResponse(page_size=1)
        ctx = self.sent[0]["contextId"]
        task = pb.Task(id="private-task", context_id=ctx)
        if len(self.sent) == 1:
            task.status.state = pb.TASK_STATE_INPUT_REQUIRED
            task.status.message.CopyFrom(
                pb.Message(
                    role=pb.ROLE_AGENT,
                    message_id="question",
                    parts=[pb.Part(text="private question")],
                )
            )
        else:
            task.status.state = pb.TASK_STATE_COMPLETED
            task.artifacts.add(
                artifact_id="private-report", parts=[pb.Part(text="private-result")]
            )
        if method == "ListTasks":
            return kind(tasks=[task], page_size=50, total_size=1)
        if method == "SendMessage":
            return kind(task=task)
        if self.cap:
            for msg in self.sent[-self.cap :]:
                task.history.append(ParseDict(msg, pb.Message()))
        return task

    async def test_short_history(self):
        self.cap = 1
        report = await probe(self.url, "secret", handoff=True)
        guidance = report["guidance"]
        self.assertEqual(guidance["readResult"], "artifact-observed")
        self.assertEqual(guidance["handoff"], "unverified")
        self.assertEqual(report["checks"]["finalLink"]["status"], "failed")
        self.assertFalse(guidance["automaticRetry"])
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn("private", json.dumps(report))
        self.assertNotIn("secret", json.dumps(report))

    async def test_no_history(self):
        self.cap = 0
        r = await probe(self.url, "one", handoff=True)
        self.assertEqual(r["guidance"]["reply"], "original-entry-only")
        self.assertEqual(r["checks"]["answer"]["status"], "not-run")
        self.assertEqual(len(self.sent), 1)

    async def test_clock_and_revocation(self):
        with patch("service_check.time.time", return_value=100):
            r = await probe(self.url, "one", handoff=True, retention=1)
        self.assertEqual(r["guidance"]["handoff"], "two-turn-observed")
        self.assertEqual(r["validUntil"], r["observed"] + 1)
        self.assertEqual(
            expire(r, r["validUntil"])["guidance"]["handoff"], "unverified"
        )
        self.sent.clear()
        r = await probe(self.url, "one", handoff=True, revoked="still-active")
        self.assertEqual(r["guidance"]["handoff"], "blocked")

    async def test_permissions(self):
        self.fail = "GetTask"
        report = await probe(self.url, "one", handoff=True)
        self.assertEqual(report["checks"]["freshRead"]["reason"], "authorization")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(report["guidance"]["handoff"], "unverified")

    async def test_no_writes_and_no_remote_probes(self):
        for opts in (
            {"handoff": True},
            {"isolated": True},
            {"grant": "x"},
            {"revoked": "x"},
        ):
            with self.assertRaises(ValueError):
                await probe("https://example.invalid", "one", **opts)
        r = await probe(self.url, "one")
        self.assertEqual(self.calls, ["ListTasks"])
        self.assertEqual(r["guidance"]["handoff"], "unverified")

    async def test_lost_acknowledgements_only_read(self):
        self.drop = 1
        r = await probe(self.url, "one", handoff=True)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(r["guidance"]["afterLostAck"], "lookup-observed")
        self.assertEqual(r["checks"]["submit"]["reason"], "transport")
        self.assertEqual(r["guidance"]["handoff"], "unverified")
        self.drop = 2
        self.sent.clear()
        r = await probe(self.url, "one", handoff=True)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(r["guidance"]["afterLostReply"], "matched-operation")
        self.assertEqual(r["checks"]["answer"]["reason"], "transport")
        self.assertEqual(r["guidance"]["handoff"], "unverified")
