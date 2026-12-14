"""Owner's allowlisted checks and caller's acceptance policy for two frozen releases."""

import asyncio
import hashlib
import subprocess
import sys
import tarfile
import time

from pip._vendor.packaging.tags import sys_tags
from pip._vendor.packaging.utils import parse_wheel_filename

TARGET = "macos-arm64-py314"
VERSION = "71d6735dcb6b560e2b1c87037fd91ed39cc53d038d82b937b215b26d84b1eae2"
OLD = "3467f219488d4d9a26379dd8a06ecd9a0e4894d2af075171c0df9f5bc8610178"
LINUX = "grpcio-1.86.0-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl"
FOREIGN = "89c611fed8c28cc7963d92ce5364f4f380c8928186db90b636046aa52944cd5c"
SDK = "agentanycast-0.7.3-py3-none-any.whl"
MAC = "grpcio-1.86.0-cp314-cp314-macosx_11_0_universal2.whl"
PINS = {
    SDK: "641817c48244d11afa8cae620f9ea74108fbf48840816d772934316908733f16",
    MAC: "d0346dfab4babf8741b403eb52bc266c832959a81fb566b9eeb6e9ab3827b7e3",
}
CHECKS = {
    "packages do not match the hashes from the requirements file": "compareArchiveHash",
    "not a supported wheel on this platform": "comparePlatformTag",
}
RESULTS = {
    "compareArchiveHash": ("SHA256 mismatch", "restorePinnedWheel"),
    "comparePlatformTag": ("incompatible wheel platform tag", "selectTargetBuild"),
}
REQUEST = (
    "Investigate the approved offline install failure for the current Work preview"
)
QUESTION = f"Allow one offline dry run and one read-only check for {TARGET}? Reply {TARGET} or decline."


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def samples(dist, root):
    for kind, pin, names in (("client", OLD, [SDK]), ("work", VERSION, [SDK, MAC])):
        archive = dist / f"agentanycast-{kind}-{TARGET}.tar.gz"
        if digest(archive) != pin:
            raise ValueError("unapproved release")
        folder = root / kind
        folder.mkdir()
        with tarfile.open(archive, "r:gz") as contents:
            lock = (
                contents.extractfile("agentanycast-client/requirements.txt")
                .read()
                .decode()
            )
            for name in names:
                file = folder / name
                file.write_bytes(
                    contents.extractfile("agentanycast-client/wheels/" + name).read()
                )
                if (
                    f"{name.split('-')[0]}=={name.split('-')[1]} --hash=sha256:{digest(file)}"
                    not in lock.splitlines()
                ):
                    raise ValueError("lock mismatch")
    linux = root / "client" / LINUX
    linux.write_bytes(
        (
            dist / "agentanycast-preview-linux-amd64-py312" / "wheels" / LINUX
        ).read_bytes()
    )
    if digest(linux) != FOREIGN:
        raise ValueError("unapproved input")
    return [(root / "client" / SDK, digest(root / "work" / SDK)), (linux, FOREIGN)]


def dry_run(file, pin):
    lock = file.parent / "probe.txt"
    lock.write_text(f"{file.as_uri()} --hash=sha256:{pin}\n")
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "--isolated",
            "install",
            "--no-index",
            "--no-cache-dir",
            "--disable-pip-version-check",
            "--no-deps",
            "--ignore-installed",
            "--dry-run",
            "--only-binary=:all:",
            "--require-hashes",
            "-r",
            str(lock),
        ],
        env={"HOME": str(file.parent), "PIP_CONFIG_FILE": "/dev/null"},
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if not result.returncode:
        return "ok"
    return next((s for s in CHECKS if s in result.stderr.lower()), "unknown")


async def choose(binary, role, signal):
    choices = CHECKS if role == "owner" else {v: k for v, k in RESULTS.values()}
    if signal not in choices:
        return "unknown"
    if binary is None:
        return choices[signal]
    proc = await asyncio.create_subprocess_exec(
        str(binary), role, signal, stdout=asyncio.subprocess.PIPE
    )
    try:
        data, _ = await asyncio.wait_for(proc.communicate(), 15)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    answer = data.decode().strip()
    return (
        answer
        if not proc.returncode
        and answer in (*choices.values(), "requestMoreEvidence", "insufficientEvidence")
        else "unknown"
    )


async def investigate(binary, file, pin, task):
    signal = await asyncio.to_thread(dry_run, file, pin)
    check = await choose(binary, "owner", signal)
    observation = "unknown"
    if check == "compareArchiveHash" and digest(file) != pin:
        observation = RESULTS[check][0]
    if check == "comparePlatformTag" and parse_wheel_filename(file.name)[3].isdisjoint(
        sys_tags()
    ):
        observation = RESULTS[check][0]
    return {
        "task": task,
        "version": VERSION,
        "target": TARGET,
        "input": file.name,
        "check": check,
        "observation": observation,
        "untested": sorted(set(RESULTS) - {check}) + ["installation", "runtime"],
        "next": "operator approval before release",
        "issued": int(time.time()),
    }


def validate(report, task, now):
    if (
        not isinstance(report, dict)
        or report.get("task") != task
        or report.get("target") != TARGET
    ):
        return "scope"
    if report.get("version") != VERSION:
        return "version"
    if type(report.get("issued")) is not int or not 0 <= now - report["issued"] < 300:
        return "expired"
    check = report.get("check")
    if (
        not isinstance(check, str)
        or check not in RESULTS
        or report.get("observation") != RESULTS[check][0]
    ):
        return "insufficient"
    expected = SDK if check == "compareArchiveHash" else LINUX
    if (
        report.get("input") != expected
        or report.get("untested")
        != sorted(set(RESULTS) - {check}) + ["installation", "runtime"]
        or report.get("next") != "operator approval before release"
        or set(report)
        != {
            "task",
            "version",
            "target",
            "input",
            "check",
            "observation",
            "untested",
            "next",
            "issued",
        }
    ):
        return "scope"
    return "valid"


async def apply(binary, report, task, root):
    reason = validate(report, task, int(time.time()))
    if reason != "valid":
        return reason
    action = await choose(binary, "caller", report["observation"])
    if action != RESULTS[report["check"]][1]:
        return action if action in ("requestMoreEvidence", "unknown") else "declined"
    file = root / "work" / {"restorePinnedWheel": SDK, "selectTargetBuild": MAC}[action]
    if await asyncio.to_thread(dry_run, file, PINS[file.name]) != "ok":
        return "failed"
    return action
