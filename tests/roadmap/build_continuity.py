"""Offline local preview. Requires the preverified macOS wheels and locked build toolchain."""

import gzip
import hashlib
import io
import tarfile
import tempfile
from pathlib import Path

from build_client import build
from build_preview import HERE, ROOT, digest

PREVIEW = "5c9c2404342590cca0442dc59ee376e34a7bf4c9e7a9cd674aaf8522f6dccfbb"
EXAMPLES = ROOT / "agentanycast/examples"


def archive(out, slug, items):
    manifest = "".join(
        f"{hashlib.sha256(v).hexdigest()}  {k}\n" for k, v in sorted(items.items())
    )
    items["SHA256SUMS"] = manifest.encode()
    target = out / (slug + ".tar.gz")
    with (
        target.open("xb") as raw,
        gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w|") as tar,
    ):
        for name, content in sorted(items.items()):
            item = tarfile.TarInfo(slug + "/" + name)
            item.size = len(content)
            tar.addfile(item, io.BytesIO(content))
    print(digest(target), target.name, flush=True)
    return f"{digest(target)}  {target.name}\n"


def package(out):
    out.mkdir(parents=True, exist_ok=True)
    sums = []
    shared = {
        "START.md": (HERE / "continuity-guide.md").read_bytes(),
        "LICENSE": (ROOT / "agentanycast/LICENSE").read_bytes(),
    }
    with tempfile.TemporaryDirectory() as tmp:
        kit = Path(tmp) / "kit.tar.gz"
        build(ROOT / "dist/agentanycast-preview-macos-arm64-py314", PREVIEW, kit)
        with tarfile.open(kit) as tar:
            tar.extractall(tmp, filter="data")
        home = Path(tmp) / "agentanycast-client"
        files = {
            str(p.relative_to(home)): p.read_bytes()
            for p in home.rglob("*")
            if p.is_file()
            and (
                p.parent.name in {"wheels", "licenses"}
                or p.name in {"requirements.txt", "read-work.mts", "PROFILE.md"}
            )
        }
        files["PARTNER.md"] = (EXAMPLES / "15-partnership/README.md").read_bytes()
        sums.append(archive(out, "intent-client", {**shared, **files}))
    reports = {
        p.name: p.read_bytes()
        for p in [
            HERE / "cooperation_check.py",
            HERE / "cooperation-cases.csv",
            HERE / "evidence/external-handoff.jsonl",
            HERE / "evidence/intent-handoff.jsonl",
        ]
    }
    sums.append(archive(out, "intent-check", {**shared, **reports}))
    samples = {
        "examples/" + str(p.relative_to(EXAMPLES)): p.read_bytes()
        for folder in ("14-private-compatibility", "16-independent-job")
        for p in (EXAMPLES / folder).glob("*")
        if p.suffix in {".py", ".mjs"}
    }
    samples["tests/roadmap/intent_handoff.py"] = (
        HERE / "intent_handoff.py"
    ).read_bytes()
    samples["tests/roadmap/service_check.py"] = (HERE / "service_check.py").read_bytes()
    samples["examples/read-work.mts"] = files["read-work.mts"]
    samples["licenses/agentanycast-ts.txt"] = files["licenses/agentanycast-ts.txt"]
    sums.append(archive(out, "intent-jobs", {**shared, **samples}))
    with (out / "SHA256SUMS").open("x") as fp:
        fp.writelines(sums)


if __name__ == "__main__":
    import sys

    package(Path(sys.argv[1]).resolve())
