"""Owner-selected release inventory exposed as one read-only, service-level MCP tool."""

import argparse
import asyncio
import hashlib
import json
import os
import re
from pathlib import Path

import httpx
import httpx2
import uvicorn
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import TextContent


def checksum(path):
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def walk_error(error):
    raise error


def verify(bundle, expected):
    """Check a private, immutable staging directory. Return no host file paths."""
    manifest = bundle / "SHA256SUMS"
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("Missing regular manifest")
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Unexpected release manifest")
    wanted = {}
    for line in raw.decode("utf-8").splitlines():
        digest, sep, name = line.partition("  ")
        if not sep or not re.fullmatch(r"[a-f0-9]{64}", digest) or not name or name in wanted:
            raise ValueError("Invalid release manifest")
        wanted[name] = digest
    if not wanted:
        raise ValueError("Empty release manifest")
    seen = set()
    mismatches = 0
    # Walk the operator's directory, never open a path supplied by a client
    # or joined from the manifest. Reject links and non-regular entries.
    for root, dirs, files in os.walk(bundle, onerror=walk_error):
        if any((Path(root) / name).is_symlink() for name in dirs):
            raise ValueError("Unexpected directory link in release")
        for filename in files:
            path = Path(root) / filename
            if path == manifest:
                continue
            if path.is_symlink() or not path.is_file():
                raise ValueError("Unexpected file type")
            name = path.relative_to(bundle).as_posix()
            seen.add(name)
            if name in wanted and checksum(path) != wanted[name]:
                mismatches += 1
    missing = len(wanted.keys() - seen)
    extra = len(seen - wanted.keys())
    return {
        "manifest": expected,
        "files": len(wanted),
        "missing": missing,
        "extra": extra,
        "changed": mismatches,
        "verified": not (missing or extra or mismatches),
    }


def service(bundle, expected):
    server = MCPServer("release-check", version="1")

    @server.tool()
    def verify_release() -> list[TextContent]:
        """Compare the owner's staged release with the approved inventory."""
        try:
            result = verify(bundle, expected)
        except (OSError, ValueError):
            result = {"verified": False, "reason": "Owner inventory unavailable or invalid"}
        return [TextContent(type="text", text=json.dumps(result))]

    return server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True)


def approved(result, expected):
    """Require a complete, consistent report before treating a check as successful."""
    return (
        isinstance(result, dict)
        and result.get("manifest") == expected
        and result.get("verified") is True
        and type(result.get("files")) is int
        and result["files"] > 0
        and all(
            type(result.get(key)) is int and result[key] == 0
            for key in ("missing", "extra", "changed")
        )
    )


def problem(code, hint, status=None):
    return {"error": code, "hint": hint, "httpStatus": status}


def diagnosis(status):
    if status in (401, 403):
        return problem(
            "access_denied", "Check peer, route grant, expiry and application access.", status
        )
    if status in (404, 405):
        return problem("route", "Check the /mcp import, export and upstream HTTP path.", status)
    if status in (502, 503, 504):
        return problem("upstream", "Check the owner node, relay and upstream service.", status)
    if status is None:
        return problem("connection", "Check the local caller listener and port.")
    return problem("protocol", "Check Streamable HTTP and verify_release support.", status)


def inventory_report(reply, expected):
    if len(reply.content) != 1 or not isinstance(reply.content[0], TextContent):
        return problem("invalid_report", "Expected one inventory report.")
    try:
        result = json.loads(reply.content[0].text)
    except ValueError:
        return problem("invalid_report", "Expected a JSON inventory report.")
    if not isinstance(result, dict):
        return problem("invalid_report", "Check the service report format.")
    if result.get("verified") is False and "manifest" not in result:
        return problem("inventory_unavailable", "Owner should check staged files and manifest.")
    if result.get("manifest") != expected:
        return problem("manifest", "Compare trusted digests on both sides before proceeding.")
    # Only emit the agreed fields. Never echo additional upstream text or paths.
    keys = ("manifest", "files", "missing", "extra", "changed", "verified")
    fields = {key: result.get(key) for key in keys}
    if approved(fields, expected):
        return fields
    counts = ("missing", "extra", "changed")
    if (
        fields["verified"] is False
        and all(type(fields[k]) is int and fields[k] >= 0 for k in ("files", *counts))
        and fields["files"] > 0
        and fields["missing"] + fields["changed"] <= fields["files"]
        and any(fields[k] for k in counts)
    ):
        return {**fields, **problem("inventory_mismatch", "Owner should review file counts.")}
    return problem("invalid_report", "Missing or inconsistent inventory fields.")


async def request_report(port, expected):
    status = None

    async def observe(response):
        nonlocal status
        # Ignore session cleanup. Preserve the failing POST during SDK teardown.
        if response.request.method == "POST" and (status is None or 200 <= status < 300):
            status = response.status_code

    try:
        async with (
            asyncio.timeout(90),
            httpx2.AsyncClient(
                trust_env=False, timeout=60, event_hooks={"response": [observe]}
            ) as http,
            Client(
                streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http),
                raise_exceptions=True,
                read_timeout_seconds=60,
                cache=None,
            ) as client,
        ):
            reply = await client.call_tool("verify_release", {})
    except (TimeoutError, httpx2.TimeoutException):
        return problem("timeout", "Check service availability and inventory size.", status)
    except (ExceptionGroup, httpx2.HTTPError, MCPError, ValueError) as exc:
        # The MCP SDK can group nested transport errors. No remote error bodies
        # belong in the caller's machine-readable result.
        if isinstance(exc, ExceptionGroup) and exc.subgroup(
            (TimeoutError, httpx2.TimeoutException)
        ):
            return problem("timeout", "Check service availability and inventory size.", status)
        return diagnosis(status)
    return inventory_report(reply, expected)


async def check(port, expected):
    result = await request_report(port, expected)
    print(json.dumps({"verified": False, **result}))
    if not result.get("verified"):
        raise SystemExit(1)


async def expect_denied(port):
    # A network failure is not evidence of successful revocation.
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=15) as client:
            reply = await client.post(f"http://127.0.0.1:{port}/mcp")
    except httpx.TimeoutException:
        issue = problem("timeout", "Check service availability before confirming revocation.")
    except httpx.HTTPError:
        issue = diagnosis(None)
    else:
        if reply.status_code == 403:
            print(json.dumps({"denied": True, "httpStatus": 403}))
            return
        issue = diagnosis(reply.status_code)
        if 200 <= reply.status_code < 300:
            issue = problem(
                "not_denied", "Check revocation and the caller port.", reply.status_code
            )
    print(json.dumps({"denied": False, **issue}))
    raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    owner = commands.add_parser("serve")
    owner.add_argument("bundle", type=Path)
    deny = commands.add_parser("expect-denied", help="Require HTTP 403 from the paired route")
    deny.add_argument("--port", required=True, type=int)
    for mode in (owner, commands.add_parser("check")):
        mode.add_argument("expected", help="Trusted SHA-256 of SHA256SUMS")
        mode.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    if not 0 < args.port < 65536:
        parser.error("Invalid port")
    if args.action == "expect-denied":
        asyncio.run(expect_denied(args.port))
        return
    if not re.fullmatch(r"[a-f0-9]{64}", args.expected):
        parser.error("Provide a lowercase SHA-256 digest and a valid port")
    if args.action == "serve":
        uvicorn.run(service(args.bundle.resolve(), args.expected), host="127.0.0.1", port=args.port)
    else:
        asyncio.run(check(args.port, args.expected))


if __name__ == "__main__":
    main()
