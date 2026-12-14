"""Replay both approved offline kits on macOS arm64, without using a real endpoint."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
APPROVED = {
    "agentanycast-delegation-macos-arm64-py314.tar.gz": "192bdfca0febb682ac5b0a7dc79a574cda46668b46965410c76761d7da68aecc",
    "agentanycast-check-v2-macos-arm64-py314.tar.gz": "d0a60d75d64ed6e5e8295d80988634644a16fc64cefadef6df140b8c9d45d7f9",
    "contrast.py": "3360933b51610f12692bf52f64dd9d9a2fff1a319e7a48fe4eb47ad51d5f0a15",
}


def verify(path):
    with path.open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != APPROVED[path.name]:
            raise ValueError(f"Unapproved file {path.name}")


def run(cwd, *args):
    return subprocess.run(
        args,
        cwd=cwd,
        env={"PATH": os.environ["PATH"], "HOME": str(cwd)},
        stdout=subprocess.PIPE,
        check=True,
        timeout=300,
    ).stdout


def install(home, dist, archive, folder, env):
    source = dist / archive
    verify(source)
    with tarfile.open(source) as tar:
        tar.extractall(home, filter="data")
    kit = home / folder
    run(kit, "shasum", "-a", "256", "-c", "SHA256SUMS")
    run(home, sys.executable, "-I", "-m", "venv", home / env)
    py = home / env / "bin/python"
    run(
        kit,
        py,
        "-I",
        "-m",
        "pip",
        "--isolated",
        "install",
        "--no-cache-dir",
        "--no-index",
        "--find-links",
        "wheels",
        "--require-hashes",
        "-r",
        "requirements.txt",
    )
    run(kit, py, "-I", "-m", "pip", "check")
    return py


def compare(name, actual):
    expected = (HERE / "evidence" / name).read_bytes().splitlines()
    lines = actual.splitlines()
    if not expected or [json.loads(v) for v in lines] != [
        json.loads(v) for v in expected
    ]:
        raise ValueError(f"Behavior changed in {name}")
    print(name, len(lines), "matched", flush=True)


def main(home, dist, baseline):
    py = install(
        home,
        dist,
        "agentanycast-delegation-macos-arm64-py314.tar.gz",
        "agentanycast-client",
        "handoff-bound",
    )
    check = install(
        home,
        dist,
        "agentanycast-check-v2-macos-arm64-py314.tar.gz",
        "agentanycast-check",
        "check",
    )
    run(
        home,
        check,
        "-I",
        "-c",
        "import importlib.util as u; assert not u.find_spec('agentanycast') and not u.find_spec('mcp')",
    )
    script = home / "agentanycast-client/compatibility/compare.py"
    compare("compatibility.jsonl", run(home, py, "-I", script))
    compare("controls.jsonl", run(home, py, "-I", script, "--guards"))
    verify(baseline)
    compare("short-history.jsonl", run(home, sys.executable, "-I", baseline, home))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("baseline", type=Path, help="The original post-S5 contrast.py")
    args = parser.parse_args()
    if args.baseline.name != "contrast.py" or sys.version_info[:2] != (3, 14):
        parser.error("Provide contrast.py and use CPython 3.14.")
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp), args.dist.resolve(), args.baseline.resolve())
