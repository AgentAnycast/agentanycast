"""Remove an isolated preview installation and verify that the owner's original work survives."""

import json
import runpy
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
verify = runpy.run_path(str(HERE / "verify_continuity.py"))
packs = verify["PACKS"]
run = verify["run"]


def exercise(home):
    import hashlib

    manifest = (packs / "SHA256SUMS").read_bytes()
    assert hashlib.sha256(manifest).hexdigest() == verify["EXPECTED"]
    for line in manifest.decode().splitlines():
        checksum, name = line.split("  ")
        if name == "intent-check.tar.gz":
            continue
        assert hashlib.sha256((packs / name).read_bytes()).hexdigest() == checksum
        with tarfile.open(packs / name) as tar:
            tar.extractall(home, filter="data")
    py = home / "disposable/bin/python"
    run(home, sys.executable, "-I", "-m", "venv", home / "disposable")
    run(
        home / "intent-client",
        py,
        "-I",
        "-m",
        "pip",
        "--isolated",
        "install",
        "--no-index",
        "--require-hashes",
        "--find-links",
        "wheels",
        "-r",
        "requirements.txt",
    )
    fixture = home / "intent-jobs/examples/14-private-compatibility"
    site = runpy.run_path(str(fixture / "compare.py"))["Site"]
    root = home / "service"
    root.mkdir()
    s = site(root, "python", "receipt")
    s.launch()
    try:
        env = s.credentials("trial")
        first = subprocess.run(
            [py.with_name("agentanycast"), "work", "start"],
            env=env,
            text=True,
            input="Compare SDK 1.0 and 1.1 on S7",
            capture_output=True,
            check=True,
            timeout=30,
        )
        task = json.loads(first.stdout)["task"]
        run(
            home,
            py,
            "-I",
            "-m",
            "pip",
            "--isolated",
            "uninstall",
            "-y",
            "agentanycast-mcp",
            "agentanycast",
        )
        assert not py.with_name("agentanycast").exists()
        run(
            home,
            py,
            "-I",
            "-c",
            "import importlib.util as u; assert not any(u.find_spec(m) for m in ('agentanycast','agentanycast_mcp'))",
        )
        original = s.rpc("GetTask", {"id": task["id"]})
        assert (
            original["id"] == task["id"] and original["contextId"] == task["contextId"]
        )
        s.change(read=False, write=False)
        assert s.rpc("GetTask", {"id": task["id"]}, denied=True) is None
        assert s.audit() == (0, 1)
        assert Path(env["AGENTANYCAST_WORK_FILE"]).is_file()
        print(
            json.dumps(
                {
                    "removed": True,
                    "originalReadable": True,
                    "revocationEnforced": True,
                    "checks": 0,
                }
            )
        )
    finally:
        s.stop()


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp))
