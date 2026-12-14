"""Reinstall the final preview without a network. Compare all deterministic trial outputs."""

import hashlib
import os
import runpy
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
EXPECTED = "3a2fdf2540965d79927fbf5501a809b76e00a62158b3e72ebd85b4902eaf6b33"
DIST = ROOT / "dist"
PACKS = DIST / "intent-local"
EVIDENCE = HERE / "evidence"
ORIGINAL = runpy.run_path(str(HERE / "verify_delegation.py"))


def run(home, *args):
    p = subprocess.run(
        args,
        cwd=home,
        capture_output=True,
        timeout=360,
        check=False,
        env={"PATH": os.environ["PATH"], "HOME": str(home)},
    )
    if p.returncode:
        raise RuntimeError(f"Failure in {Path(args[0]).name}: {p.stderr[-1000:]!r}")
    return p.stdout


def verify(home):
    manifest = (PACKS / "SHA256SUMS").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != EXPECTED:
        raise ValueError("Unexpected distribution manifest")
    for line in manifest.decode().splitlines():
        digest, name = line.split("  ", 1)
        path = PACKS / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Changed archive {name}")
        with tarfile.open(path) as tar:
            tar.extractall(home, filter="data")
        run(
            home / name.removesuffix(".tar.gz"),
            "shasum",
            "-a",
            "256",
            "-c",
            "SHA256SUMS",
        )
    client = home / "intent-client"
    sample = home / "intent-jobs"
    check = home / "intent-check"
    py = home / "new/bin/python"
    legacy = home / "old"
    legacy.mkdir()
    ORIGINAL["install"](
        legacy,
        DIST,
        "agentanycast-delegation-macos-arm64-py314.tar.gz",
        "agentanycast-client",
        "env",
    )
    run(home, sys.executable, "-I", "-m", "venv", home / "new")
    run(
        client,
        py,
        "-I",
        "-m",
        "pip",
        "--isolated",
        "install",
        "--no-index",
        "--no-cache-dir",
        "--find-links",
        "wheels",
        "--require-hashes",
        "-r",
        "requirements.txt",
    )
    run(home, py, "-I", "-m", "pip", "check")
    run(home, py.with_name("agentanycast"), "partner", "--help")
    run(home, py.with_name("agentanycast"), "work", "--help")
    print("Verified archives, isolated install and entry points", flush=True)

    def compare(name, interpreter, script, *args):
        raw = run(home, interpreter, "-I", script, *args)
        ORIGINAL["compare"](name + ".jsonl", raw)
        if name in ("external-handoff", "intent-handoff"):
            trace = home / (name + ".jsonl")
            trace.write_bytes(raw)
            run(
                check,
                sys.executable,
                "-I",
                check / "cooperation_check.py",
                trace,
                *args,
            )

    examples = ROOT / "agentanycast/examples"
    trials = []

    def enqueue(*args):
        trials.append(args)

    enqueue("partnership", sys.executable, examples / "15-partnership/compare.py")
    enqueue("jobs", sys.executable, sample / "examples/16-independent-job/exercise.py")
    enqueue("knowledge-intent", py, examples / "17-decision-study/knowledge.py")
    enqueue("intent-upgrade", py, HERE / "intent_upgrade.py", legacy)
    enqueue("path-study", py, examples / "17-decision-study/paths.py")
    enqueue(
        "compatibility", py, sample / "examples/14-private-compatibility/compare.py"
    )
    enqueue(
        "controls",
        py,
        sample / "examples/14-private-compatibility/compare.py",
        "--guards",
    )
    enqueue("purpose", sys.executable, HERE / "purpose_baseline.py")
    enqueue("intent-handoff", py, sample / "tests/roadmap/intent_handoff.py")
    enqueue(
        "external-handoff", py, sample / "tests/roadmap/intent_handoff.py", "--external"
    )

    with ThreadPoolExecutor(max_workers=3) as pool:
        runs = [pool.submit(compare, *args) for args in trials]
        for result in runs:
            result.result()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        verify(Path(folder))
