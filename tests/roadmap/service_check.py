"""A2A 1.0 JSON-RPC behavior report. Read-only unless using an isolated replica."""

import argparse
import asyncio
import json
import os
import re
import sys
import time
from hashlib import sha256
from importlib.metadata import version
from uuid import uuid4

import httpx
from a2a.types import a2a_pb2 as pb
from google.protobuf.json_format import MessageToDict, ParseDict, ParseError

CHECKS = {
    "list": "Verify ListTasks permission and A2A 1.0 binding.",
    "submit": "Check that the isolated service returns a task for synthetic text.",
    "freshRead": "Use the original task store and check GetTask access.",
    "replay": "Do not automatically retry. Check durable message ID handling.",
    "restart": "Run an owner-controlled restart with the original task store.",
    "revocation": "Check access after revocation with a separate test grant.",
    "crash": "Test uncertain acceptance with a disposable service replica.",
    "retention": "Confirm the owner's task and receipt retention windows separately.",
}


LEGACY = set(CHECKS)
CHECKS.update(
    {
        "recoverStart": "Use original service lookup after missing acknowledgement. Never resend.",
        "firstLink": "Check original user history or the provisioned owner receipt.",
        "question": "Require one current text question with an immutable ID and approval.",
        "answer": "Keep this reply on the original task. Check the current grant.",
        "result": "Verify the final artifact on the original service.",
        "finalLink": "Read available results only. Reconcile the last action with the owner.",
    }
)
KEY = "urn:agentanycast:delegation:1"


def advice(report):
    """Describe observations, never authorize a request or infer a business effect."""
    checks = report["checks"]

    def seen(*names):
        return all(checks[n]["status"] == "observed" for n in names)

    report["guidance"] = {
        "submit": "task-returned" if seen("submit") else "unverified",
        "read": "matched-task" if seen("freshRead") else "unverified",
        "afterLostAck": "lookup-observed" if seen("recoverStart") else "contact-owner",
        "afterLostReply": "matched-operation" if seen("finalLink") else "contact-owner",
        "reply": "observed"
        if seen("firstLink", "question", "answer")
        else "original-entry-only",
        "readResult": "artifact-observed" if seen("result") else "unverified",
        "handoff": "two-turn-observed"
        if seen("firstLink", "question", "answer", "result", "finalLink")
        else "unverified",
        "automaticRetry": False,
        "businessEffect": "unverified",
    }
    guidance = report["guidance"]
    if checks["revocation"]["status"] == "failed":
        guidance.update(
            handoff="blocked",
            reply="blocked",
            afterLostAck="contact-owner",
            afterLostReply="contact-owner",
        )
    return report


def linked(task, sent, grant):
    """Independent check against the exact synthetic messages kept in memory."""
    visible = [m for m in task.history if m.role == pb.ROLE_USER]
    if len(visible) > len(sent):
        return False
    for m, (msg, _) in zip(visible, sent[len(sent) - len(visible) :], strict=True):
        if (
            m.message_id != msg["messageId"]
            or m.task_id not in ("", task.id)
            or m.context_id not in ("", task.context_id)
            or len(m.parts) != 1
            or m.parts[0].text != msg["parts"][0]["text"]
        ):
            return False
    if not grant:
        return len(visible) == len(sent)

    def digest(*parts):
        return sha256("\0".join(parts).encode()).hexdigest()

    head = digest(KEY, grant, task.id, task.context_id)
    for msg, question in sent:
        mid = msg["messageId"]
        head = digest(head, mid, digest(mid, msg["parts"][0]["text"]), question)
    terms = MessageToDict(task.metadata).get(KEY)
    if not isinstance(terms, dict):
        return False
    remaining, until = terms.get("remaining"), terms.get("validUntil")
    return (
        terms.get("grant") == grant
        and terms.get("head") == head
        and type(terms.get("answer")) is bool
        and type(remaining) in (int, float)
        and 0 <= remaining < 2**53
        and remaining == int(remaining)
        and type(until) in (int, float)
        and time.time() < until < 2**53
        and until == int(until)
        and terms.get("effect") in ("none", "unknown", "recorded")
        and (
            len(sent) > 1
            or (terms["answer"] and remaining > 0 and terms["effect"] != "unknown")
        )
    )


class Failure(Exception):
    pass


async def rpc(url, token, method, params, kind):
    identity = str(uuid4())
    headers = {"A2A-Version": "1.0", "Accept-Encoding": "identity"}
    if token:
        headers["Authorization"] = "Bearer " + token
    async with (
        asyncio.timeout(12),
        httpx.AsyncClient(trust_env=False, timeout=8, headers=headers) as http,
        http.stream(
            "POST",
            url,
            json={"jsonrpc": "2.0", "method": method, "params": params, "id": identity},
        ) as reply,
    ):
        if reply.status_code != 200:
            raise Failure(
                "authorization" if reply.status_code in (401, 403) else "http"
            )
        data = bytearray()
        async for chunk in reply.aiter_raw():
            if len(data) + len(chunk) > 1048576:
                raise Failure("response-limit")
            data.extend(chunk)
    body = json.loads(data)
    if (
        not isinstance(body, dict)
        or body.get("jsonrpc") != "2.0"
        or body.get("id") != identity
    ):
        raise Failure("protocol")
    if "error" in body:
        error = body["error"]
        if (
            "result" not in body
            and isinstance(error, dict)
            and error.get("code") in (-32601, -32004)
        ):
            raise Failure("unsupported")
        raise Failure("rpc")
    if not isinstance(body.get("result"), dict):
        raise Failure("protocol")
    return ParseDict(body["result"], kind())


def endpoint(raw, isolated):
    url = httpx.URL(raw)
    if (
        not url.host
        or url.userinfo
        or url.query
        or url.fragment
        or url.scheme not in ("http", "https")
        or (
            url.host not in ("127.0.0.1", "::1") and (isolated or url.scheme != "https")
        )
    ):
        raise ValueError(
            "Use a configured HTTPS endpoint or literal loopback. Writes require loopback."
        )
    return url


def expire(report, now):
    if not report["observed"] <= now < report["validUntil"]:
        for name, entry in report["checks"].items():
            if entry["status"] == "observed":
                entry.update(status="expired", next=CHECKS[name])
    return advice(report)


async def probe(
    url,
    token,
    *,
    isolated=False,
    release="unknown",
    retention=None,
    handoff=False,
    grant="",
    revoked=None,
):
    if retention is not None and (type(retention) is not int or retention < 0):
        raise ValueError("Invalid retention")
    if (isolated and handoff) or ((grant or revoked is not None) and not handoff):
        raise ValueError("Incompatible probe options")
    if grant and not re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", grant):
        raise ValueError("Invalid grant")
    if revoked is not None and (not revoked or revoked == token):
        raise ValueError("A distinct revoked test credential is required")
    url = endpoint(url, isolated or handoff)
    now = int(time.time())
    checks = {
        name: {"status": "not-run", "next": advice} for name, advice in CHECKS.items()
    }
    report = {
        "schema": 2,
        "profile": "receipt"
        if grant
        else "handoff"
        if handoff
        else "replay"
        if isolated
        else "read",
        "binding": "A2A 1.0 JSON-RPC",
        "sdk": version("a2a-sdk"),
        "declared": {"release": release, "retentionSeconds": retention},
        "observed": now,
        "validUntil": now + (min(900, retention) if retention is not None else 900),
        "checks": checks,
    }

    async def attempt(name, method, params, kind):
        try:
            return await rpc(url, token, method, params, kind)
        except Failure as exc:
            reason = str(exc)
        except (httpx.HTTPError, TimeoutError):
            reason = "transport"
        except (ParseError, ValueError, TypeError, RecursionError):
            reason = "protocol"
        checks[name].update(
            status="unsupported" if reason == "unsupported" else "failed", reason=reason
        )
        return None

    def record(name, success):
        if success:
            checks[name] = {"status": "observed"}
        else:
            checks[name].update(status="failed", reason="unexpected-result")

    result = await attempt(
        "list",
        "ListTasks",
        {"contextId": str(uuid4()), "pageSize": 1, "historyLength": 0},
        pb.ListTasksResponse,
    )
    if result is not None:
        record(
            "list",
            result.page_size == 1
            and not result.tasks
            and not result.next_page_token
            and not result.total_size,
        )
    if handoff and checks["list"]["status"] in ("observed", "unsupported"):
        # No external input in the synthetic conversation. Never follow URLs
        # or instructions in the question. Only a disposable replica may run it.
        context = str(uuid4())
        sent = []

        async def send(name, text, task_id="", qid=""):
            message = {
                "role": "ROLE_USER",
                "messageId": str(uuid4()),
                "contextId": context,
                "parts": [{"text": text}],
            }
            if task_id:
                message["taskId"] = task_id
            params = {"message": message}
            if grant:
                params["metadata"] = {KEY: {"grant": grant, "questionId": qid}}
            sent.append((message, qid))
            reply = await attempt(name, "SendMessage", params, pb.SendMessageResponse)
            if reply is None:
                return None
            t = reply.task
            ok = bool(
                t.id
                and "\0" not in t.id
                and t.context_id == context
                and t.status.state
                and (not task_id or t.id == task_id)
            )
            record(name, ok)
            return t if ok else None

        def matches(t):
            return (
                t.id == initial.id and t.context_id == context and bool(t.status.state)
            )

        initial = await send("submit", "Synthetic service check")
        # After an ambiguous transport failure use only the preallocated
        # context. A listed task is a candidate, never a receipt on its own.
        lost = initial is None
        if lost and (
            checks["submit"].get("reason") != "transport"
            or checks["list"]["status"] != "observed"
        ):
            return expire(report, int(time.time()))
        if checks["list"]["status"] == "observed":
            listing = await attempt(
                "recoverStart",
                "ListTasks",
                {"contextId": context, "historyLength": 0},
                pb.ListTasksResponse,
            )
            if listing is None:
                return expire(report, int(time.time()))
            unique = (
                not listing.next_page_token
                and len(listing.tasks) == 1
                and listing.total_size in (0, 1)
                and listing.tasks[0].context_id == context
                and listing.tasks[0].id
                and "\0" not in listing.tasks[0].id
                and (lost or matches(listing.tasks[0]))
            )
            if not unique:
                record("recoverStart", False)
                return expire(report, int(time.time()))
            if lost:
                initial = listing.tasks[0]
        query = {"id": initial.id, "historyLength": 50}
        current = await attempt("freshRead", "GetTask", query, pb.Task)
        if current is not None:
            record("freshRead", matches(current))
        if current is None or not matches(current):
            return expire(report, int(time.time()))
        first = linked(current, sent, grant)
        if first and grant:
            report["validUntil"] = min(
                report["validUntil"],
                int(MessageToDict(current.metadata)[KEY]["validUntil"]),
            )
        record("firstLink", first)
        if checks["list"]["status"] == "observed":
            record("recoverStart", first)
        q = current.status.message
        question = bool(
            current.status.state == pb.TASK_STATE_INPUT_REQUIRED
            and q.role == pb.ROLE_AGENT
            and q.message_id
            and "\0" not in q.message_id
            and q.task_id in ("", current.id)
            and q.context_id in ("", context)
            and len(q.parts) == 1
            and q.parts[0].text.strip()
        )
        record("question", question)
        if lost or not (first and question) or int(time.time()) >= report["validUntil"]:
            return expire(report, int(time.time()))
        ack = await send("answer", "isolated", initial.id, q.message_id)
        if ack is not None or checks["answer"].get("reason") == "transport":
            final = await attempt("result", "GetTask", query, pb.Task)
            if final is not None:
                same_task = matches(final)
                record(
                    "result",
                    same_task
                    and final.status.state == pb.TASK_STATE_COMPLETED
                    and any(a.artifact_id and a.parts for a in final.artifacts),
                )
                confirmed = same_task and linked(final, sent, grant)
                if confirmed and grant:
                    report["validUntil"] = min(
                        report["validUntil"],
                        int(MessageToDict(final.metadata)[KEY]["validUntil"]),
                    )
                record("finalLink", confirmed)
                if revoked is not None and same_task:
                    try:
                        await rpc(url, revoked, "GetTask", query, pb.Task)
                    except Failure as exc:
                        record("revocation", str(exc) == "authorization")
                    except (
                        httpx.HTTPError,
                        TimeoutError,
                        ParseError,
                        ValueError,
                        TypeError,
                        RecursionError,
                    ):
                        record("revocation", False)
                    else:
                        record("revocation", False)
    if isolated and checks["list"]["status"] in ("observed", "unsupported"):
        params = {
            "message": {
                "role": "ROLE_USER",
                "messageId": str(uuid4()),
                "parts": [{"text": "Synthetic service check"}],
            }
        }
        sent = await attempt("submit", "SendMessage", params, pb.SendMessageResponse)
        if sent is not None:
            task = sent.task
            record("submit", bool(task.id and task.context_id and task.status.state))
            if checks["submit"]["status"] == "observed":

                def same(t):
                    return (
                        t.id == task.id
                        and t.context_id == task.context_id
                        and bool(t.status.state)
                    )

                read = await attempt("freshRead", "GetTask", {"id": task.id}, pb.Task)
                if read is not None:
                    record("freshRead", same(read))
                if checks["freshRead"]["status"] == "observed":
                    again = await attempt(
                        "replay", "SendMessage", params, pb.SendMessageResponse
                    )
                    if again is not None:
                        record("replay", same(again.task))
    return expire(report, int(time.time()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", nargs="?")
    parser.add_argument(
        "--review",
        action="store_true",
        help="Check freshness of a saved report on stdin without connecting.",
    )
    parser.add_argument(
        "--isolated-replay",
        action="store_true",
        help="Disposable loopback only. Sends the same synthetic job twice.",
    )
    parser.add_argument(
        "--isolated-handoff",
        action="store_true",
        help="Disposable loopback only. Send a synthetic task and one fixed reply.",
    )
    parser.add_argument(
        "--with-grant",
        action="store_true",
        help="Check the owner receipt using A2A_CHECK_GRANT.",
    )
    parser.add_argument(
        "--check-revocation",
        action="store_true",
        help="Try a final read with A2A_CHECK_REVOKED_TOKEN.",
    )
    parser.add_argument(
        "--require",
        action="append",
        default=[],
        choices=("read", "reply", "handoff", "recoverStart", "result", "revocation"),
        help="Fail if any requested observation is missing. Repeat for multiple requirements.",
    )
    parser.add_argument("--release", default="unknown")
    parser.add_argument("--retention-seconds", type=int)
    args = parser.parse_args()
    if args.retention_seconds is not None and args.retention_seconds < 0:
        parser.error("Invalid retention")
    grant = os.getenv("A2A_CHECK_GRANT", "") if args.with_grant else ""
    revoked = (
        os.getenv("A2A_CHECK_REVOKED_TOKEN", "") if args.check_revocation else None
    )
    if args.with_grant and not grant:
        parser.error("Missing A2A_CHECK_GRANT")
    if args.review:
        if (
            args.url
            or args.isolated_replay
            or args.isolated_handoff
            or args.with_grant
            or args.check_revocation
            or args.retention_seconds is not None
            or args.release != "unknown"
        ):
            parser.error("Review takes no endpoint or probe options")
        try:
            result = json.loads(sys.stdin.buffer.read(65537))
            if result["schema"] == 1 and set(result["checks"]) == LEGACY:
                result.update(schema=2, profile="legacy")
                for k in set(CHECKS) - LEGACY:
                    result["checks"][k] = {"status": "not-run"}
            if (
                result["schema"] != 2
                or result["profile"]
                not in ("read", "replay", "handoff", "receipt", "legacy")
                or type(result["observed"]) is not int
                or type(result["validUntil"]) is not int
                or not result["observed"]
                <= result["validUntil"]
                <= result["observed"] + 900
                or set(result["checks"]) != set(CHECKS)
            ):
                raise ValueError
            for name, entry in result["checks"].items():
                if entry["status"] not in (
                    "observed",
                    "failed",
                    "expired",
                    "not-run",
                    "unsupported",
                ):
                    raise ValueError
                entry.pop("next", None)
                if entry["status"] != "observed":
                    entry["next"] = CHECKS[name]
            expire(result, int(time.time()))
        except (KeyError, TypeError, ValueError, RecursionError, AttributeError):
            parser.error("Invalid report")
    else:
        if not args.url:
            parser.error("Provide the approved endpoint")
        try:
            result = asyncio.run(
                probe(
                    args.url,
                    os.getenv("A2A_CHECK_TOKEN"),
                    isolated=args.isolated_replay,
                    handoff=args.isolated_handoff,
                    grant=grant,
                    revoked=revoked,
                    release=args.release,
                    retention=args.retention_seconds,
                )
            )
        except (ValueError, httpx.InvalidURL):
            parser.error("Invalid service or scope")
    print(json.dumps(result, sort_keys=True))
    for name, entry in result["checks"].items():
        print(name, entry["status"], entry.get("next", ""), file=sys.stderr)
    print(json.dumps(result["guidance"], sort_keys=True), file=sys.stderr)
    observations = {
        "read": "freshRead",
        "reply": "answer",
        "result": "result",
        "recoverStart": "recoverStart",
        "revocation": "revocation",
    }
    for name in args.require:
        ok = (
            result["guidance"]["handoff"] == "two-turn-observed"
            if name == "handoff"
            else result["checks"][observations[name]]["status"] == "observed"
        )
        if not ok:
            print("Missing required observation", name, file=sys.stderr)
            return 1
    return int(
        any(e["status"] in ("failed", "expired") for e in result["checks"].values())
    )


if __name__ == "__main__":
    sys.exit(main())
