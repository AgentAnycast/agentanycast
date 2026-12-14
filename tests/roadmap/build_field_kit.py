"""Wrap a verified offline preview with the two-party exercise, licenses and local timer."""

import argparse
import gzip
import hashlib
import io
import json
import os
import tarfile
from pathlib import Path
from tempfile import NamedTemporaryFile

from build_preview import wheel_lock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EXAMPLE = ROOT / "examples/10-private-service"


def payload(bundle, expected):
    source = bundle / "SHA256SUMS"
    if source.is_symlink() or not source.is_file():
        raise ValueError("Missing regular preview manifest")
    manifest = source.read_bytes()
    if hashlib.sha256(manifest).hexdigest() != expected:
        raise ValueError("Untrusted preview manifest")
    listed = {}
    for line in manifest.decode().splitlines():
        digest, name = line.split("  ", 1)
        if name in listed or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("Invalid preview inventory")
        listed[name] = digest
    if (
        not {"bin/agentanycastd", "bin/agentanycast-relay", "prepare.py", "requirements.txt"}
        <= listed.keys()
    ):
        raise ValueError("Incomplete preview")
    seen = set()
    for path in bundle.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("Unexpected link or special file")
        if path.is_file():
            seen.add(path.relative_to(bundle).as_posix())
    if seen != set(listed) | {"SHA256SUMS"}:
        raise ValueError("Preview contains missing or additional files")
    wheels = {
        Path(name).name: sha
        for name, sha in listed.items()
        if Path(name).parent == Path("wheels") and name.endswith(".whl")
    }
    if hashlib.sha256(wheel_lock(wheels)).hexdigest() != listed["requirements.txt"]:
        raise ValueError("Dependency lock does not match preview wheels")
    yield "preview/SHA256SUMS", manifest
    for name, digest in sorted(listed.items()):
        data = (bundle / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Preview digest mismatch for {name}")
        yield "preview/" + name, data
    yield "START.md", (EXAMPLE / "field-guide.md").read_bytes()
    yield "release_check.py", (EXAMPLE / "release_check.py").read_bytes()
    yield "value_trial.py", (HERE / "value_trial.py").read_bytes()
    yield "rehearse.py", (EXAMPLE / "rehearse.py").read_bytes()
    mcp = ROOT.parent / "agentanycast-mcp"
    yield "paired.py", (mcp / "src/agentanycast_mcp/paired.py").read_bytes()
    yield "paired_tools.py", (HERE / "paired_tools.py").read_bytes()
    for repo in (
        "agentanycast",
        "agentanycast-node",
        "agentanycast-relay",
        "agentanycast-python",
        "agentanycast-mcp",
    ):
        yield "licenses/" + repo + ".txt", (ROOT.parent / repo / "LICENSE").read_bytes()


def build(bundle, expected, output):
    if output.exists() or output.is_symlink() or output.resolve().is_relative_to(bundle.resolve()):
        raise ValueError("Choose a new archive outside the preview")
    with NamedTemporaryFile(dir=output.parent) as tmp:
        with (
            gzip.GzipFile(filename="", fileobj=tmp, mode="wb", mtime=0, compresslevel=4) as gz,
            tarfile.open(fileobj=gz, mode="w|") as archive,
        ):
            for name, data in payload(bundle, expected):
                info = tarfile.TarInfo("agentanycast-field/" + name)
                info.mode = 0o755 if name.startswith("preview/bin/") else 0o644
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        tmp.flush()
        tmp.seek(0)
        checksum = hashlib.file_digest(tmp, "sha256").hexdigest()
        os.link(tmp.name, output)
    return {"archive": output.name, "sha256": checksum, "preview": expected}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("expected", help="Independently recorded preview SHA256SUMS digest")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.bundle, args.expected, args.output)))
