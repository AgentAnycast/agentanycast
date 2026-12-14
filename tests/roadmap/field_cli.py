"""Run the field guide in separate processes from an extracted, installed field kit."""

import argparse
import contextlib
import json
import os
import socket
import subprocess as sp
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from selectors import EVENT_READ, DefaultSelector
from tempfile import TemporaryDirectory

PY = sys.executable
node = "preview/bin/agentanycastd"


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return str(s.getsockname()[1])


def cmd(*args, rc=0):
    r = sp.run(args, check=False, capture_output=True, text=True, timeout=30)
    assert r.returncode == rc, (r.stdout, r.stderr[-300:])
    return r.stdout


@contextlib.contextmanager
def run(*args):
    p = sp.Popen(args, stdout=sp.PIPE, stderr=sp.DEVNULL, bufsize=0)
    try:
        yield p
    finally:
        if p.poll() is None:
            p.terminate()
        p.wait(timeout=8)


def read_line(proc, prefix):
    with DefaultSelector() as sel:
        sel.register(proc.stdout, EVENT_READ)
        if not sel.select(15):
            raise TimeoutError(f"Missing {prefix} from peer")
        line = proc.stdout.readline().decode().strip()
    assert line.startswith(prefix), line
    return line.removeprefix(prefix)


def exercise(expected):
    with TemporaryDirectory(dir="/tmp") as home, ExitStack() as stack:
        owner = Path(home) / "o"
        caller = Path(home) / "c"
        local, remote, listen = port(), port(), port()
        tool = [PY, "-B", "release_check.py"]
        prepare = [PY, "-B", "preview/prepare.py"]
        service = stack.enter_context(run(*tool, "serve", "preview", expected, "--port", local))
        deadline = time.monotonic() + 30
        while True:
            try:
                with socket.create_connection(("127.0.0.1", int(local)), timeout=1):
                    break
            except OSError:
                if time.monotonic() >= deadline or service.poll() is not None:
                    raise RuntimeError("Owner MCP service did not start") from None
                time.sleep(0.05)
        cmd(
            *prepare,
            "owner",
            owner,
            "--path",
            "/mcp",
            "--upstream",
            f"http://127.0.0.1:{local}/mcp",
            "--listen",
            f"/ip4/127.0.0.1/tcp/{listen}",
        )
        a = stack.enter_context(run(node, "-config", owner / "node.toml"))
        who = read_line(a, "PEER_ID=")
        addr = read_line(a, "LISTEN_ADDR=")
        assert addr.endswith("/p2p/" + who)
        cmd(*prepare, "caller", caller, "--path", "/mcp", "--port", remote, "--owner", addr)
        b = stack.enter_context(run(node, "-config", caller / "node.toml"))
        peer = read_line(b, "PEER_ID=")
        options = ["-config", owner / "node.toml", "-path", "/mcp", "-peer", peer]
        deny = [*tool, "expect-denied", "--port", remote]
        assert json.loads(cmd(*deny))["httpStatus"] == 403
        check = [*tool, "check", expected, "--port", remote]
        blocked = json.loads(cmd(*check, rc=1))
        assert blocked["error"] == "access_denied" and blocked["httpStatus"] == 403, blocked
        cmd(node, "pair", "allow", *options, "-ttl", "10m")
        try:
            assert json.loads(cmd(*deny, rc=1))["denied"] is False
            result = json.loads(cmd(*tool, "check", expected, "--port", remote))
            assert result["verified"] and result["files"] > 0
            wrong = json.loads(cmd(*tool, "check", "0" * 64, "--port", remote, rc=1))
            assert wrong["verified"] is False and wrong["error"] == "manifest", wrong
            service.terminate()
            service.wait(timeout=8)
            offline = json.loads(cmd(*check, rc=1))
            assert offline["error"] == "upstream" and offline["httpStatus"] == 502, offline
        finally:
            cmd(node, "pair", "revoke", *options)
        assert json.loads(cmd(*deny))["httpStatus"] == 403
        b.terminate()
        b.wait(timeout=8)
        disconnected = json.loads(cmd(*deny, rc=1))
        assert not disconnected["denied"] and disconnected["error"] == "connection"
        print(
            json.dumps(
                {
                    "commandsVerified": True,
                    "inventory": result,
                    "failures": [r["error"] for r in (blocked, wrong, offline, disconnected)],
                }
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("expected", help="Trusted inner SHA256SUMS digest")
    args = parser.parse_args()
    if not __debug__ or os.environ.get("PYTHONPATH"):
        parser.error("Require assertions and no PYTHONPATH overrides")
    os.chdir(args.kit)
    exercise(args.expected)
