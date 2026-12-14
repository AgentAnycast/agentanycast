"""Build a node-free offline client using a verified preview's dependency wheels."""

import argparse
import gzip
import hashlib
import io
import re
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from build_preview import HERE, ROOT, digest, wheel_lock


def build(preview, expected, output, *, check_only=False):
    manifest = (preview / "SHA256SUMS").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != expected:
        raise ValueError("Preview manifest mismatch")
    with TemporaryDirectory() as tmp:
        deps = Path(tmp) / "deps"
        deps.mkdir()
        wheels = Path(tmp) / "wheels"
        for line in manifest.decode().splitlines():
            checksum, name = line.split("  ", 1)
            if not name.startswith("wheels/"):
                continue
            filename = Path(name).name
            if name != "wheels/" + filename or not filename.endswith(".whl"):
                raise ValueError("Invalid wheel path")
            if filename.split("-")[0] in {"agentanycast", "agentanycast_mcp"}:
                continue
            data = (preview / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != checksum:
                raise ValueError(f"Dependency mismatch: {filename}")
            (deps / filename).write_bytes(data)
        targets = (
            ["a2a-sdk==1.4.1", "httpx==0.29.0"]
            if check_only
            else [
                str(ROOT / "agentanycast-python"),
                str(ROOT / "agentanycast-mcp") + "[paired]",
            ]
        )
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "pip",
                "--isolated",
                "wheel",
                "--no-build-isolation",
                "--no-cache-dir",
                "--no-index",
                "--find-links",
                str(deps),
                "-w",
                str(wheels),
                *targets,
            ],
            check=True,
        )
        items = {"wheels/" + p.name: p.read_bytes() for p in wheels.glob("*.whl")}
        items["requirements.txt"] = wheel_lock(
            {p.name: digest(p) for p in wheels.glob("*.whl")}
        )
        items["SERVICE.md"] = (
            (HERE / "service-check.md").read_text().split("[Comparison tests]")[0].encode()
        )
        items["PROFILE.md"] = (
            ROOT / "agentanycast/docs/delegation-profile.md"
        ).read_bytes()
        if check_only:
            items["service_check.py"] = (HERE / "service_check.py").read_bytes()
            items["LICENSE"] = (ROOT / "agentanycast/LICENSE").read_bytes()
            items["START.md"] = (
                """# A2A standalone service check

Verify the archive digest before extraction on macOS arm64 with Python 3.14. Use only authorized test endpoints.

```sh
unset PYTHONPATH
shasum -a 256 -c SHA256SUMS
python3.14 -m venv ../check-env
p="$PWD/../check-env/bin/python"
"$p" -I -m pip --isolated install --no-cache-dir --no-index --find-links wheels --require-hashes -r requirements.txt
"$p" -I -m pip check
"$p" -I service_check.py --help
```

See SERVICE.md for report interpretation and PROFILE.md for optional receipts. Verify access and scope first. Upgrade in a fresh environment. Revoke test rights and clean up local data when done.
"""
            ).encode()
        else:
            for stem in [
                "paired_tools",
                "ambiguous_submission",
                "private_http",
                "standard_protocols",
                "delegation_baseline",
                "work_handoff",
                "work_maintenance",
                "work_binding",
                "service_check",
                "value_trial",
            ]:
                items[stem + ".py"] = (HERE / (stem + ".py")).read_bytes()
            for name in ("compare.py", "owner.py", "owner.mjs", "README.md"):
                items["compatibility/" + name] = (
                    ROOT / "agentanycast/examples/14-private-compatibility" / name
                ).read_bytes()
            items["read-work.mts"] = (
                ROOT / "agentanycast-ts/scripts/read-work.mts"
            ).read_bytes()
            items["licenses/agentanycast-ts.txt"] = (
                ROOT / "agentanycast-ts/LICENSE"
            ).read_bytes()
            items["START.md"] = (
                ROOT / "agentanycast/examples/12-existing-service/README.md"
            ).read_bytes()
            # A standalone kit must not refer to repository-only paths.
            trial = (ROOT / "agentanycast/docs/delegation-trial.md").read_text()
            items["TRIAL.md"] = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", trial).encode()
            for repo in ["agentanycast", "agentanycast-python", "agentanycast-mcp"]:
                items[f"licenses/{repo}.txt"] = (ROOT / repo / "LICENSE").read_bytes()
        items["SHA256SUMS"] = "".join(
            f"{hashlib.sha256(items[name]).hexdigest()}  {name}\n"
            for name in sorted(items)
        ).encode()
        with (
            output.open("xb") as raw,
            gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as gz,
            tarfile.open(fileobj=gz, mode="w|") as tar,
        ):
            for name, data in sorted(items.items()):
                prefix = "agentanycast-check/" if check_only else "agentanycast-client/"
                info = tarfile.TarInfo(prefix + name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    print(digest(output), output.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("preview", type=Path)
    parser.add_argument("expected")
    parser.add_argument("output", type=Path)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    build(args.preview, args.expected, args.output, check_only=args.check_only)
