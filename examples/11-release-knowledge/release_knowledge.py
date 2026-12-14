"""A2A business logic for a release desk. The owner supplies two approved lock snapshots."""

import hashlib
import json
import re
from uuid import uuid4

from a2a.helpers.proto_helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor
from a2a.server.tasks import TaskUpdater
from a2a.types import a2a_pb2 as pb

QUESTION = "Can both builds reuse one unchanged dependency lock?"
PIN = re.compile(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9.+!_-]+) --hash=sha256:([0-9a-f]{64})")


def read_lock(file, approved):
    raw = file.read_bytes()
    if hashlib.sha256(raw).hexdigest() != approved:
        raise ValueError("Lock does not match the owner-approved snapshot")
    pins = {}
    for line in raw.decode().splitlines():
        match = PIN.fullmatch(line)
        if not match:
            raise ValueError("Expected a single exact pin and digest per line")
        package, version, digest = match.groups()
        name = re.sub(r"[-_.]+", "-", package).lower()
        if name in pins:
            raise ValueError("Duplicate normalized package")
        pins[name] = version, digest
    if not pins:
        raise ValueError("Empty lock")
    return pins


class ReleaseKnowledge(AgentExecutor):
    def __init__(self, left, right, *, disclose_names=False):
        self.citations = [left[1], right[1]]
        a, b = read_lock(*left), read_lock(*right)
        common = a.keys() & b.keys()
        self.groups = {
            "onlyLeft": sorted(a.keys() - b.keys()),
            "onlyRight": sorted(b.keys() - a.keys()),
            "versionChanged": sorted(k for k in common if a[k][0] != b[k][0]),
            "sameVersionDifferentHash": sorted(
                k for k in common if a[k][0] == b[k][0] and a[k][1] != b[k][1]
            ),
        }
        self.disclose_names = disclose_names
        self.shared = len(common)
        self.snapshot = hashlib.sha256(
            json.dumps([self.citations, disclose_names]).encode()
        ).hexdigest()

    def report(self, scope):
        if scope != "counts" and not (scope == "differences" and self.disclose_names):
            return None
        result = {
            "scope": scope,
            "samePinsAndHashes": not any(self.groups.values()),
            "common": self.shared,
            "counts": {key: len(items) for key, items in self.groups.items()},
            "lockSha256": self.citations,
        }
        if scope == "differences":
            result["packages"] = self.groups
        return result

    async def execute(self, context, queue):
        update = TaskUpdater(queue, context.task_id, context.context_id)
        text = context.get_user_input()
        if context.current_task is None:
            await queue.enqueue_event(new_task_from_user_message(context.message))
            if text != QUESTION:
                await update.reject()
                return
            choices = "counts or differences" if self.disclose_names else "counts"
            await update.requires_input(
                pb.Message(
                    role=pb.ROLE_AGENT,
                    message_id=str(uuid4()),
                    parts=[pb.Part(text=f"Choose {choices}. Reply decline to stop.")],
                    metadata={"snapshot": self.snapshot},
                )
            )
            return
        # A pending question must not silently apply to a different pair of releases.
        status = context.current_task.status
        report = self.report(text)
        if (
            status.state != pb.TASK_STATE_INPUT_REQUIRED
            or status.message.metadata.fields["snapshot"].string_value != self.snapshot
            or report is None
        ):
            await update.reject()
            return
        await update.add_artifact(
            [pb.Part(text=json.dumps(report, sort_keys=True), media_type="application/json")],
            name="lock-comparison",
        )
        await update.complete()

    async def cancel(self, context, queue):
        await TaskUpdater(queue, context.task_id, context.context_id).cancel()
