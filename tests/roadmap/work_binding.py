"""Isolated work handoff with a dedicated trust root and a recycled loopback port."""

import asyncio
import ipaddress
import json
import os
import socket
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from a2a.server.tasks import InMemoryTaskStore
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from mcp import StdioServerParameters
from mcp.client import Client

from ambiguous_submission import RecordedDiagnosis
from standard_protocols import diagnosis_app, diagnosis_card


def certificate(home, name, root=None):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    issuer, signer = (root[0].subject, root[1]) if root else (subject, key)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.BasicConstraints(ca=root is None, path_length=None), critical=True
        )
    )
    if root:
        builder = builder.add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
    cert = builder.sign(signer, hashes.SHA256())
    pem = home / (name + ".pem")
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    if root:
        secret = home / (name + ".key")
        secret.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return pem, secret
    return cert, key, pem


@asynccontextmanager
async def host(app, port, leaf):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                ssl_certfile=str(leaf[0]),
                ssl_keyfile=str(leaf[1]),
                log_level="error",
            )
        )
        running = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if running.done():
                        await running
                        raise RuntimeError("server stopped")
                    await asyncio.sleep(0.01)
            yield
        finally:
            server.should_exit = True
            await running


async def main(home):
    original = certificate(home, "original")
    other = certificate(home, "other")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"https://127.0.0.1:{port}/a2a"
    owner = RecordedDiagnosis()
    store = InMemoryTaskStore()
    requests = []

    async def counted(scope, receive, send):
        if scope["type"] == "http":
            requests.append(scope["method"])
        await service(scope, receive, send)

    env = {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "AGENTANYCAST_A2A_SERVICE": "partner/diagnostics",
        "AGENTANYCAST_A2A_SUBJECT": "client-a",
        "AGENTANYCAST_A2A_TOKEN": "test-client-a",
        "AGENTANYCAST_WORK_IDENTITY": "service",
        "AGENTANYCAST_WORK_CA": str(original[2]),
        "AGENTANYCAST_A2A_URL": url,
        "AGENTANYCAST_WORK_FILE": str(home / "work.sqlite"),
        "AGENTANYCAST_WORK_WRITER": "coordinated",
    }

    async def cli(*args, text="", error=False, **changes):
        proc = await asyncio.create_subprocess_exec(
            Path(sys.executable).with_name("agentanycast"),
            "work",
            *args,
            env={**env, **changes},
            stdin=-1,
            stdout=-1,
        )
        data, _ = await proc.communicate(text.encode())
        assert bool(proc.returncode) == error, data
        return json.loads(data)

    service = diagnosis_app(
        diagnosis_card(url, "JSONRPC"), "/a2a", executor=owner, task_store=store
    )

    async def typescript(task, *, revoked=False):
        script = Path(__file__).with_name("read-work.mts")
        if not script.exists():
            script = (
                Path(__file__).resolve().parents[3]
                / "agentanycast-ts/scripts/read-work.mts"
            )
        proc = await asyncio.create_subprocess_exec(
            "node",
            str(script),
            sys.executable,
            env={**env, **({"AGENTANYCAST_A2A_TOKEN": "invalid"} if revoked else {})},
            stdout=-1,
        )
        data, _ = await proc.communicate()
        assert proc.returncode == int(revoked), data
        result = json.loads(data)
        if revoked:
            assert result == {"error": "authentication"}
            return
        assert result == {
            "task": task["id"],
            "contextId": task["contextId"],
            "state": task["status"]["state"],
            "identityMode": "service",
            "identityNotice": "共享服务身份 / Shared service identity",
        }

    async with host(counted, port, certificate(home, "first", original)):
        started = await cli("start", text="approved build")
        assert (
            started["identityMode"] == "service"
            and "共享服务身份" in started["identityNotice"]
        )
    requests.clear()
    service = diagnosis_app(diagnosis_card(url, "JSONRPC"), "/a2a")
    async with host(counted, port, certificate(home, "replacement", other)):
        failed = await cli("status", error=True)
        assert failed["kind"] == "transport", failed
        assert (
            "scope"
            in (await cli("status", error=True, AGENTANYCAST_WORK_CA=str(other[2])))[
                "error"
            ]
        )
        assert (
            "scope"
            in (await cli("status", error=True, AGENTANYCAST_WORK_IDENTITY="user"))[
                "error"
            ]
        )
        assert not requests
    service = diagnosis_app(
        diagnosis_card(url, "JSONRPC"), "/a2a", executor=owner, task_store=store
    )
    async with host(counted, port, certificate(home, "rotated", original)):
        env["AGENTANYCAST_A2A_TOKEN"] = "test-client-a-rotated"
        if "--typescript" in sys.argv:
            await typescript(started["task"])
            await typescript(started["task"], revoked=True)
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-I",
                "-B",
                "-m",
                "agentanycast_mcp.paired",
                "--work",
                "--allow",
                "answer",
            ],
            env=env,
        )
        async with Client(params, cache=None, read_timeout_seconds=45) as client:
            reply = await client.call_tool("work_status", {})
            current = json.loads(reply.content[0].text)
            assert not reply.is_error and current == {
                **started,
                "actions": ["status", "answer"],
            }, current
            answer = await client.call_tool(
                "work_answer",
                {"revision": current["revision"], "text": "isolated runner"},
            )
            done = json.loads(answer.content[0].text)
            assert not answer.is_error and done["task"]["id"] == started["task"]["id"]
            assert done["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
        if "--typescript" in sys.argv:
            await typescript(done["task"])
        assert len(owner.executions) == 2
        print(
            json.dumps(
                {
                    "reusedPortRequests": 0,
                    "sameTask": True,
                    "rotatedLeaf": True,
                    "events": len(owner.executions),
                }
            )
        )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Enable assertions")
    with TemporaryDirectory() as folder:
        asyncio.run(main(Path(folder)))
