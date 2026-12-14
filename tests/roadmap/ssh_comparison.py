"""Compare the same diagnosis over an explicitly authorized OpenSSH tunnel."""

import asyncio
from contextlib import asynccontextmanager
import getpass
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory

import httpx

from private_http import serve, unused_port
from standard_protocols import check_a2a, check_mcp, diagnosis_app, diagnosis_card, mcp_service


@asynccontextmanager
async def process_ready(command, port, logfile):
    with logfile.open("w+") as log:
        process = await asyncio.create_subprocess_exec(*command, stdout=log, stderr=log)
        try:
            async with asyncio.timeout(7):
                while True:
                    if process.returncode is not None:
                        raise RuntimeError(f"{command[0]} exited with {process.returncode}")
                    try:
                        _, connection = await asyncio.open_connection("127.0.0.1", port)
                    except OSError:
                        await asyncio.sleep(0.03)
                    else:
                        connection.close()
                        await connection.wait_closed()
                        break
            yield
        except BaseException:
            log.seek(0)
            print(log.read())
            raise
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    process.kill()
                    await process.wait()


async def run_ssh(home, a2a_dest, mcp_dest, a2a_port, mcp_port):
    for name in ("host", "client"):
        keygen = await asyncio.create_subprocess_exec(
            "/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(home / name)
        )
        if await keygen.wait() != 0:
            raise RuntimeError("failed to generate the test key")

    ssh_port = unused_port()
    (home / "known").write_text(f"[127.0.0.1]:{ssh_port} " + (home / "host.pub").read_text())
    config = home / "sshd.conf"
    config.write_text(
        f"Port {ssh_port}\nListenAddress 127.0.0.1\n"
        f"HostKey {home / 'host'}\nAuthorizedKeysFile {home / 'client.pub'}\n"
        f"PidFile {home / 'sshd.pid'}\n"
        "PubkeyAuthentication yes\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
        "MaxSessions 0\nAllowAgentForwarding no\nAllowStreamLocalForwarding no\n"
        "AllowTcpForwarding local\n"
        f"PermitOpen 127.0.0.1:{a2a_dest} 127.0.0.1:{mcp_dest}\n"
    )
    server = ["/usr/sbin/sshd", "-D", "-e", "-f", str(config)]
    client = [
        "/usr/bin/ssh", "-F", "/dev/null", "-N", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={home / 'known'}",
        "-o", "GlobalKnownHostsFile=/dev/null", "-o", "ExitOnForwardFailure=yes",
        "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
        "-i", str(home / "client"), "-p", str(ssh_port),
        "-L", f"127.0.0.1:{a2a_port}:127.0.0.1:{a2a_dest}",
        "-L", f"127.0.0.1:{mcp_port}:127.0.0.1:{mcp_dest}",
        f"{getpass.getuser()}@127.0.0.1",
    ]
    async with process_ready(server, ssh_port, home / "server.log"):
        async with process_ready(client, a2a_port, home / "client.log"):
            card = diagnosis_card(f"http://127.0.0.1:{a2a_port}/a2a", "JSONRPC")
            async with httpx.AsyncClient(timeout=8) as http:
                a2a = await check_a2a(http, card)
            mcp = await check_mcp(f"http://127.0.0.1:{mcp_port}/mcp")
            return {"transport": "OpenSSH local forwarding", "a2a": a2a, "mcp": mcp}


async def main():
    # OpenSSH checks the entire authorized-keys path under StrictModes.
    with TemporaryDirectory(prefix=".aa-ssh-", dir=Path.home()) as directory:
        a2a_port, mcp_port = unused_port(), unused_port()
        with socket.socket() as a2a, socket.socket() as mcp:
            a2a.bind(("127.0.0.1", 0))
            mcp.bind(("127.0.0.1", 0))
            card = diagnosis_card(f"http://127.0.0.1:{a2a_port}/a2a", "JSONRPC")
            async with serve(diagnosis_app(card, "/a2a"), a2a), serve(
                mcp_service().streamable_http_app(stateless_http=True), mcp
            ):
                result = await run_ssh(
                    Path(directory), a2a.getsockname()[1], mcp.getsockname()[1], a2a_port, mcp_port
                )
                print(json.dumps(result))


if __name__ == "__main__":
    asyncio.run(main())
