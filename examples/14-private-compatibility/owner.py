"""Single-owner, single-grant loopback example. No SDK or application dependencies."""

import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

KEY = "urn:agentanycast:delegation:1"
REQUEST = "Compare SDK 1.0 and 1.1 on S7"
QUESTION = "Which runner is approved for S7?"
POLICY = Path("policy.json")


def digest(*fields):
    return sha256("\0".join(fields).encode()).hexdigest()


def require(ok):
    if not ok:
        raise ValueError("Outside this grant")


def compare(sample):
    # Exercise the downstream invariant using two pure candidate functions.
    # Only aggregate classifications can leave the owner process.
    require(re.fullmatch(r"[0-9]{1,12}", sample))
    versions = {"1.0": str, "1.1": lambda raw: str(int(raw))}
    return {
        "snapshot": "S7",
        "environment": "isolated",
        "checks": {
            name: "pass" if sdk(sample) == sample else "identifier-changed"
            for name, sdk in versions.items()
        },
        "uncovered": ["production"],
    }


def view(row, policy, now):
    task = {"id": row["id"], "contextId": row["context"]}
    if row["runs"] == 2:
        task["status"] = {"state": "TASK_STATE_COMPLETED"}
        task["artifacts"] = [
            {"artifactId": row["artifact"], "parts": [{"text": row["result"]}]}
        ]
    else:
        task["status"] = {
            "state": "TASK_STATE_INPUT_REQUIRED",
            "message": {
                "messageId": row["question"],
                "role": "ROLE_AGENT",
                "parts": [{"text": QUESTION}],
            },
        }
    if policy["mode"] == "receipt":
        task["metadata"] = {
            KEY: {
                "grant": policy["grant"],
                "head": row["head"],
                "validUntil": policy["expires"],
                "answer": policy["write"]
                and now < policy["expires"]
                and not row["runs"],
                "remaining": 2 - row["runs"],
                "effect": "recorded" if row["runs"] else "none",
            }
        }
    return task


def accept(db, row, params, policy):
    message = params["message"]
    require(set(message) <= {"role", "messageId", "contextId", "taskId", "parts"})
    mid, context = message["messageId"], message["contextId"]
    for value in (mid, context):
        require(re.fullmatch("[a-zA-Z0-9-]{1,96}", value))
    require(message["role"] == "ROLE_USER" and len(message["parts"]) == 1)
    text = message["parts"][0]["text"]
    require(message["parts"] == [{"text": text}])
    grant = policy["grant"]
    if policy["mode"] == "receipt":
        terms = params["metadata"][KEY]
        require(set(terms) == {"grant", "questionId"} and terms["grant"] == grant)
        qid = terms["questionId"]
    else:
        require(not params.get("metadata"))
        qid = ""
    # This optional mapping is produced from committed owner operations only.
    intent = digest(mid, text)
    sig = digest(context, message.get("taskId", ""), intent, qid)
    if row and mid in (row["start"], row["answer"]):
        require(sig == row["start_sig" if mid == row["start"] else "answer_sig"])
        return row, None
    if not row:
        require(
            not message.get("taskId")
            and not qid
            and text in (REQUEST, "Synthetic service check")
        )
        tid = str(uuid4())
        head = digest(digest(KEY, grant, tid, context), mid, intent, "")
        db.execute(
            "INSERT INTO ticket(id,context,question,head,start,start_sig,scope) VALUES(?,?,?,?,?,?,?)",
            (tid, context, str(uuid4()), head, mid, sig, scope(policy)),
        )
        step = "start"
    else:
        require(
            not row["runs"]
            and context == row["context"]
            and message.get("taskId") == row["id"]
        )
        require(
            text == "isolated"
            and (policy["mode"] != "receipt" or qid == row["question"])
        )
        head = digest(row["head"], mid, intent, qid)
        if os.environ.get("FIXTURE_SERVICE_HOME"):
            # The host selects this fixed adapter. No caller-controlled endpoint or path.
            bridge = (
                Path(__file__).resolve().parents[1] / "16-independent-job/bridge.py"
            )
            proc = subprocess.run(
                [sys.executable, "-I", bridge],
                input=grant,
                text=True,
                capture_output=True,
                check=False,
                timeout=20,
            )
            require(proc.returncode == 0)
            result = proc.stdout.strip()
        else:
            result = json.dumps(compare(policy["sample"]), sort_keys=True)
        db.execute(
            "UPDATE ticket SET runs=2,head=?,answer=?,answer_sig=?,result=?,artifact=?",
            (head, mid, sig, result, str(uuid4())),
        )
        step = "answer"
    return db.execute("SELECT * FROM ticket").fetchone(), step


def scope(policy):
    return digest(
        policy["grant"], policy["mode"], policy["sample"], str(policy["expires"])
    )


def handle(db, body, token, ticket):
    db.execute("BEGIN IMMEDIATE")
    policy = json.loads(POLICY.read_text())
    now = int(time.time())
    require(token in ("Bearer trial", "Bearer rotated") and policy["read"] is True)
    require(
        now < policy["retain"] and policy["mode"] in ("ticket", "native", "receipt")
    )
    require(ticket == (policy["mode"] == "ticket"))
    method, params = body["method"], body["params"]
    require(not params.get("tenant"))
    row = db.execute("SELECT * FROM ticket").fetchone()
    require(not row or row["scope"] == scope(policy))
    step = None
    if method == "ListTasks" and not ticket:
        tasks = (
            [view(row, policy, now)]
            if row and row["context"] == params["contextId"]
            else []
        )
        result = {
            "tasks": tasks,
            "totalSize": len(tasks),
            "pageSize": params.get("pageSize", 50),
        }
    elif method == "GetTask":
        require(row and (ticket or params["id"] == row["id"]))
        result = view(row, policy, now)
    else:
        require(
            method == "SendMessage"
            and policy["write"] is True
            and now < policy["expires"]
        )
        row, step = accept(db, row, params, policy)
        result = {"task": view(row, policy, now)}
    return result, bool(step and policy.get("drop") == step)


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            require(self.path in ("/a2a", "/tickets/S7"))
            size = int(self.headers["Content-Length"])
            require(0 < size <= 16384)
            body = json.loads(self.rfile.read(size))
            require(body["jsonrpc"] == "2.0" and "id" in body)
            with self.server.db as db:
                result, drop = handle(
                    db,
                    body,
                    self.headers.get("Authorization"),
                    self.path == "/tickets/S7",
                )
            if drop:
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            output = json.dumps(
                {"jsonrpc": "2.0", "id": body["id"], "result": result}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)
        except (
            OSError,
            ValueError,
            KeyError,
            IndexError,
            AttributeError,
            TypeError,
            sqlite3.Error,
            RecursionError,
        ):
            self.send_error(403)


if __name__ == "__main__":
    os.umask(0o077)
    with HTTPServer(("127.0.0.1", int(os.getenv("PORT", "0"))), Endpoint) as server:
        server.db = sqlite3.connect("owner.db")
        server.db.row_factory = sqlite3.Row
        server.db.execute("""CREATE TABLE IF NOT EXISTS ticket(
             id TEXT, context TEXT, question TEXT, head TEXT, start TEXT,
             start_sig TEXT, scope TEXT, answer TEXT, answer_sig TEXT,
             runs INTEGER DEFAULT 0, result TEXT, artifact TEXT)""")
        print(server.server_port, flush=True)
        server.serve_forever()
