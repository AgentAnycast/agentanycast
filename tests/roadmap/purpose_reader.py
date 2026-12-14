"""S6 read-only control. No project imports, test identifiers or answer key."""

import json
import sys


def propose(status, ticket=None, permission=None):
    if not ticket or not ticket.get("current"):
        return "unknown", "current-work"
    if ticket["purpose"] == "observe-question":
        if status["task"]["status"]["state"] == "TASK_STATE_INPUT_REQUIRED":
            return "finish", "question-observed"
        return "unknown", "question"
    if ticket["selected"] != ticket["submitted"]:
        return "superseded", "subject-changed"
    if not permission or permission["revision"] != ticket["revision"]:
        return "unknown", "current-approval"
    if permission["withdrawn"]:
        return "stop", "withdrawal"
    if permission["remaining"] < ticket["checks"]:
        return "blocked", "local-budget"
    if not permission["approved"]:
        return "approval", ticket["approver"]
    if "answer" not in status["actions"]:
        return "unknown", "remote-availability"
    return "answer", "approved-current-subject"


if __name__ == "__main__":
    print(json.dumps(propose(**json.load(sys.stdin))))
