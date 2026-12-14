"""Measure incremental local node and relay costs. Requires psutil in the probe environment."""

import argparse
import asyncio
import json
import logging
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import psutil
from path_cost import probe, workflows
from private_http import relay

BUDGET = 4 * 1024 * 1024


def disk(home):
    return sum(p.stat().st_size for p in home.rglob("*") if p.is_file())


def cpu(process):
    times = process.cpu_times()
    return times.user + times.system


async def profile(bundle, path, count):
    node = (bundle / "bin/agentanycastd").resolve()
    router = (bundle / "bin/agentanycast-relay").resolve()
    processes = {}

    async def measured(a2a, mcp, repetitions):
        for child in psutil.Process().children():
            if Path(child.exe()) == router:
                processes["relay"] = child
            elif Path(child.exe()) == node:
                config = Path(child.cmdline()[-1])
                assert config.parent.parent == home
                processes[config.parent.name] = child
        assert set(processes) == (
            {"caller", "owner", "relay"} if path == "relay" else {"caller", "owner"}
        )
        await asyncio.sleep(1)
        before = {name: cpu(p) for name, p in processes.items()}
        start = time.monotonic()
        await asyncio.sleep(5)
        idle_seconds = time.monotonic() - start
        idle = {name: cpu(p) for name, p in processes.items()}
        resident = {name: p.memory_info().rss for name, p in processes.items()}
        peak = resident.copy()
        initial = disk(home)
        samples = 0
        start = time.monotonic()
        job = asyncio.create_task(workflows(a2a, mcp, repetitions))
        try:
            while not job.done():
                for name, p in processes.items():
                    peak[name] = max(peak[name], p.memory_info().rss)
                samples += 1
                await asyncio.wait([job], timeout=0.05)
        finally:
            if not job.done():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
        result = job.result()
        elapsed = time.monotonic() - start
        metrics = {}
        for name, p in processes.items():
            metrics[name] = {
                "idleCpuMs": round(1000 * (idle[name] - before[name]), 2),
                "activeCpuMs": round(1000 * (cpu(p) - idle[name]), 2),
                "idleRss": resident[name],
                "peakSampleRss": max(peak[name], p.memory_info().rss),
            }
        return {
            **result,
            "processes": metrics,
            "samples": samples,
            "idleSeconds": round(idle_seconds, 3),
            "activeSeconds": round(elapsed, 3),
            "beforeBytes": initial,
            "afterBytes": disk(home),
        }

    with TemporaryDirectory(dir="/tmp", prefix="aa-usage-") as tmp:
        home = Path(tmp)
        async with relay(
            router if path == "relay" else None, home, circuit_bytes=BUDGET
        ) as circuit:
            data = await probe(node, home, circuit, count, path, measured)
            if circuit:
                events = [
                    json.loads(line) for line in (home / "owner/logs").read_text().splitlines()
                ]
                assert {e["byte_limit"] for e in events if e.get("msg") == "relay reserved"} == {
                    BUDGET
                }
        assert all(not p.is_running() for p in processes.values())
        data["stoppedBytes"] = disk(home)
    assert not home.exists()
    return {"path": path, **data, "cleaned": True}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--count", type=int, default=100)
    args = parser.parse_args()
    if not __debug__ or args.count < 1:
        parser.error("Require enabled assertions and positive count")
    logging.disable(logging.INFO)
    for path in ("direct", "relay"):
        async with asyncio.timeout(180):
            print(json.dumps(await profile(args.bundle, path, args.count)), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
