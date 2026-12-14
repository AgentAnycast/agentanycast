"""Build a platform-specific offline preview and verify its installed entry points."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
LINUX_IMAGE = (
    "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def wheel_lock(hashes):
    """Canonical single-platform lock shared by the builder and delivery check."""
    if not hashes:
        raise ValueError("Missing preview wheels")
    locked = []
    for filename, sha in sorted(hashes.items()):
        name, version, *_ = filename.split("-")
        locked.append(f"{name}=={version} --hash=sha256:{sha}")
    return ("\n".join(locked) + "\n").encode()


def run(*args, **environment):
    subprocess.run(
        args, check=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **environment)
    )


def install_rpc_check(bundle):
    descriptor = bundle / "rpc.bin"
    subprocess.run(
        [
            os.environ.get("BUF_BIN", "buf"),
            "build",
            "--as-file-descriptor-set",
            "--exclude-source-info",
            "-o",
            descriptor.resolve(),
        ],
        cwd=ROOT / "agentanycast/proto",
        check=True,
    )
    sdk = ROOT / "agentanycast-python"
    expected = (sdk / "src/agentanycast/_generated/.proto-hash").read_text().strip()
    if digest(descriptor) != expected:
        raise ValueError("SDK and main RPC descriptors differ")
    shutil.copy2(sdk / "scripts/check_rpc.py", bundle)
    return expected


def build(bundle, work, linux):
    binaries = work / "build"
    target = {"GOOS": "linux", "GOARCH": "amd64", "CGO_ENABLED": "0"} if linux else {}
    run("bash", HERE / "build_baseline.sh", binaries, **target)
    (bundle / "bin").mkdir(parents=True)
    for binary in ("agentanycastd", "agentanycast-relay", "profile_peer"):
        shutil.copy2(binaries / binary, bundle / "bin")
    wheels = bundle / "wheels"
    dependencies = ["a2a-sdk[http-server,sqlite]==1.4.1", "mcp==2.3.0"]
    sdk = ROOT / "agentanycast-python"
    if linux:
        wheels.mkdir()
        run(
            "docker",
            "run",
            "--rm",
            "--platform",
            "linux/amd64",
            "-v",
            f"{sdk}:/sdk:ro",
            "-v",
            f"{wheels}:/wheels",
            LINUX_IMAGE,
            "python",
            "-m",
            "pip",
            "wheel",
            "--wheel-dir",
            "/wheels",
            "/sdk[a2a,mcp-http]",
            *dependencies,
        )
    else:
        run(
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--wheel-dir",
            wheels,
            f"{sdk}[a2a,mcp-http]",
            *dependencies,
        )
    inventory_hashes = {wheel.name: digest(wheel) for wheel in wheels.glob("*.whl")}
    (bundle / "requirements.txt").write_bytes(wheel_lock(inventory_hashes))
    for script in (
        "standard_protocols",
        "private_http",
        "ambiguous_submission",
        "task_cli",
        "pairing",
        "path_cost",
        "profile_interop",
        "independent_recovery",
        "service_migration",
        "relay_recovery",
        "mcp_resource_ownership",
        "native_result",
        "native_cancel",
    ):
        shutil.copy2(HERE / f"{script}.py", bundle)
    shutil.copy2(ROOT / "agentanycast/docs/private-http-profile.md", bundle)
    shutil.copy2(ROOT / "agentanycast/examples/10-private-service/prepare.py", bundle)
    sources = {}
    for repo in (
        "agentanycast",
        "agentanycast-node",
        "agentanycast-relay",
        "agentanycast-python",
        "agentanycast-identity",
    ):

        def git(*args, repo=repo):
            return subprocess.check_output(["git", "-C", ROOT / repo, *args], text=True).strip()

        sources[repo] = {
            "head": git("rev-parse", "HEAD"),
            "modified": bool(git("status", "--porcelain")),
        }
    info = {
        "channel": "local-preview",
        "profile": "/agentanycast/private-http/0.1.0",
        "system": "Linux" if linux else platform.system(),
        "machine": "x86_64" if linux else platform.machine(),
        "python": "cpython-312" if linux else sys.implementation.cache_tag,
        "sources": sources,
        "rpcDescriptorSha256": install_rpc_check(bundle),
    }
    if linux:
        info["image"] = LINUX_IMAGE
    (bundle / "preview.json").write_text(json.dumps(info, indent=2) + "\n")


def inventory(bundle):
    return [
        f"{digest(path)}  {path.relative_to(bundle)}"
        for path in sorted(bundle.rglob("*"))
        if path.is_file() and path != bundle / "SHA256SUMS"
    ]


def verify(bundle, work):
    environment = work / "offline"
    run(sys.executable, "-m", "venv", environment)
    python = environment / "bin/python"
    run(
        python,
        "-m",
        "pip",
        "--isolated",
        "install",
        "--no-index",
        "--no-cache-dir",
        "--require-hashes",
        "--find-links",
        bundle / "wheels",
        "-r",
        bundle / "requirements.txt",
    )
    run(python, "-m", "pip", "check")
    run(python, "-I", "-B", bundle / "check_rpc.py", bundle / "rpc.bin")
    node = bundle / "bin/agentanycastd"
    relay = bundle / "bin/agentanycast-relay"
    run(python, "-B", bundle / "native_cancel.py", node)
    for route in ([], ["--relay", relay]):
        run(python, "-B", bundle / "pairing.py", node, *route)
        run(python, "-B", bundle / "task_cli.py", node, *route)
        run(python, "-B", bundle / "profile_interop.py", node, bundle / "bin/profile_peer", *route)
    run(python, "-B", bundle / "independent_recovery.py", bundle)
    run(python, "-B", bundle / "private_http.py", node, "--relay", relay)
    run(python, "-B", bundle / "path_cost.py", node, relay, "--count", "2")
    run(python, "-B", bundle / "service_migration.py", "verify", node, relay)


def verify_isolated(bundle):
    run(
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--platform",
        "linux/amd64",
        "--network=none",
        "--cap-drop=ALL",
        "-v",
        f"{bundle}:/preview:ro",
        "-v",
        f"{Path(__file__).resolve()}:/build_preview.py:ro",
        LINUX_IMAGE,
        "python",
        "-B",
        "-c",
        "import socket, platform, sys; from build_preview import verify, Path; "
        "assert platform.machine() == 'x86_64' and sys.version_info[:2] == (3, 12); "
        "assert [name for _, name in socket.if_nameindex()] == ['lo']; "
        "print('Linux amd64 offline verification', socket.if_nameindex(), flush=True); "
        "verify(Path('/preview'), Path('/tmp'))",
    )


def seal_and_verify(bundle, work, linux):
    checksums = inventory(bundle)
    # Recovery probes use the actual manifest as their input. Seal it before
    # either platform runs, then verify both inventory and manifest afterwards.
    manifest = bundle / "SHA256SUMS"
    contents = "\n".join(checksums) + "\n"
    manifest.write_text(contents)
    if linux:
        verify_isolated(bundle)
    else:
        verify(bundle, work)
    if inventory(bundle) != checksums or manifest.read_text() != contents:
        raise RuntimeError("Package contents changed during verification")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--linux-amd64", action="store_true", help="Build and test with Docker")
    args = parser.parse_args()
    destination = args.destination.resolve()
    if destination.exists():
        parser.error("select a new output directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as directory:
        work = Path(directory)
        bundle = work / "preview"
        build(bundle, work, args.linux_amd64)
        seal_and_verify(bundle, work, args.linux_amd64)
        bundle.rename(destination)
    print(f"SHA256SUMS digest: {digest(destination / 'SHA256SUMS')}")


if __name__ == "__main__":
    main()
