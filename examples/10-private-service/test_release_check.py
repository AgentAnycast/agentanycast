"""Negative controls for the staged-release tool and local-only setup."""

import hashlib
import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

from mcp.types import TextContent
from prepare import config
from release_check import approved, inventory_report, verify


class ReleaseCheck(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.bundle = self.root / "staged"
        self.bundle.mkdir()
        self.entry = self.bundle / "report"
        self.entry.write_bytes(b"approved")
        content = (hashlib.sha256(b"approved").hexdigest() + "  report\n").encode()
        (self.bundle / "SHA256SUMS").write_bytes(content)
        self.expected = hashlib.sha256(content).hexdigest()

    def test_changed_missing_extra_and_wrong_manifest(self):
        self.assertTrue(verify(self.bundle, self.expected)["verified"])
        self.entry.write_bytes(b"altered")
        changed = verify(self.bundle, self.expected)
        self.assertEqual(changed["changed"], 1)
        self.assertFalse(changed["verified"])
        self.entry.rename(self.bundle / "unknown")
        replaced = verify(self.bundle, self.expected)
        self.assertEqual((replaced["missing"], replaced["extra"]), (1, 1))
        self.assertFalse(replaced["verified"])
        with self.assertRaises(ValueError):
            verify(self.bundle, "0" * 64)

    def test_client_rejects_inconsistent_success(self):
        valid = verify(self.bundle, self.expected)
        self.assertTrue(approved(valid, self.expected))
        for key in valid:
            self.assertFalse(approved({k: v for k, v in valid.items() if k != key}, self.expected))
        for key, value in (
            ("files", 0),
            ("files", True),
            ("changed", 1),
            ("missing", False),
            ("extra", -1),
            ("manifest", "0" * 64),
            ("verified", 1),
        ):
            self.assertFalse(approved({**valid, key: value}, self.expected))

    def test_no_links(self):
        (self.bundle / "link").symlink_to(self.root)
        with self.assertRaises(ValueError):
            verify(self.bundle, self.expected)

    def test_root_upstream_does_not_expand_the_export(self):
        args = SimpleNamespace(
            side="owner",
            directory=self.root,
            path="/a2a",
            upstream="http://127.0.0.1:9999/",
            relay=None,
            listen="/ip4/127.0.0.1/tcp/9100",
        )
        _, contents = config(args)
        self.assertIn('upstream = "http://127.0.0.1:9999/"', contents)
        self.assertIn('path = "/a2a"', contents)
        args.path = "/"
        with self.assertRaises(ValueError):
            config(args)

    def test_no_untrusted_service(self):
        for upstream in (
            "http://127.0.0.1:9999",
            "http://127.0.0.1:9999//",
            "http://127.0.0.1:9999/?",
            "http://127.0.0.1:9999/#abc",
            "http://example.invalid:8000/mcp",
            "http://user@127.0.0.1:8000/mcp",
            "http://127.0.0.1:8000/mcp?token=private",
            "http://127.0.0.1:8000/../rpc",
        ):
            with self.subTest(upstream=upstream), self.assertRaises(ValueError):
                config(
                    SimpleNamespace(
                        side="owner",
                        directory=self.root,
                        path="/mcp",
                        upstream=upstream,
                        relay=None,
                        listen="/ip4/127.0.0.1/tcp/1",
                    )
                )

    def test_only_inventory_fields_leave_the_service(self):
        def report(data):
            content = TextContent(type="text", text=json.dumps({**data, "private": "local path"}))
            return inventory_report(SimpleNamespace(content=[content]), self.expected)

        valid = verify(self.bundle, self.expected)
        self.assertEqual(report(valid), valid)
        self.assertEqual(report({**valid, "files": True})["error"], "invalid_report")
        self.assertEqual(report({**valid, "manifest": "0" * 64})["error"], "manifest")
        self.assertEqual(report({"verified": False})["error"], "inventory_unavailable")
        self.entry.write_bytes(b"different")
        result = report(verify(self.bundle, self.expected))
        self.assertEqual(result["error"], "inventory_mismatch")
        self.assertEqual(result["changed"], 1)
        self.assertNotIn("private", result)

    def test_http_failures_are_not_inventory_results_or_revocation_proof(self):
        class Reply(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(self.server.code)
                self.end_headers()
                self.wfile.write(b"owner-private-information")

            def log_message(self, *args):
                pass

        def call(action, code, category):
            cmd = [sys.executable, "-B", str(Path(__file__).with_name("release_check.py")), action]
            if action == "check":
                cmd.append(self.expected)
            process = subprocess.run(
                cmd + ["--port", str(port)], check=False, timeout=15, capture_output=True
            )
            self.assertEqual(process.returncode, 1, process.stderr)
            self.assertNotIn(b"owner-private-information", process.stdout + process.stderr)
            self.assertNotIn(b"Traceback", process.stderr)
            data = json.loads(process.stdout)
            self.assertEqual(data["error"], category)
            self.assertEqual(data["httpStatus"], code)
            self.assertIs(data["verified" if action == "check" else "denied"], False)

        with HTTPServer(("127.0.0.1", 0), Reply) as server:
            port = server.server_port
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for code, category in [
                    (403, "access_denied"),
                    (404, "route"),
                    (502, "upstream"),
                    (200, "protocol"),
                ]:
                    server.code = code
                    call("check", code, category)
                call("expect-denied", 200, "not_denied")
            finally:
                server.shutdown()
                thread.join()
        call("check", None, "connection")
        call("expect-denied", None, "connection")

    def test_changed_and_unavailable_staging_over_mcp(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        tool = [sys.executable, "-B", str(Path(__file__).with_name("release_check.py"))]
        args = [self.expected, "--port", str(port)]
        with subprocess.Popen(
            [*tool, "serve", self.bundle, *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as service:
            try:
                deadline = time.monotonic() + 15
                while True:
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=1):
                            break
                    except OSError:
                        if service.poll() is not None or time.monotonic() >= deadline:
                            self.fail("MCP service failed to start")
                        time.sleep(0.05)
                for code in ("inventory_mismatch", "inventory_unavailable"):
                    if code == "inventory_mismatch":
                        self.entry.write_bytes(b"private content")
                        (self.bundle / "private-filename").touch()
                    else:
                        (self.bundle / "SHA256SUMS").unlink()
                    response = subprocess.run(
                        [*tool, "check", *args],
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=20,
                    )
                    self.assertEqual(response.returncode, 1, response.stderr)
                    for secret in ("private-filename", "private content", str(self.root)):
                        self.assertNotIn(secret, response.stdout + response.stderr)
                    report = json.loads(response.stdout)
                    self.assertIs(report["verified"], False)
                    self.assertEqual(report["error"], code)
                    if code == "inventory_mismatch":
                        self.assertEqual((report["changed"], report["extra"]), (1, 1))
            finally:
                service.terminate()
                service.wait(timeout=10)
