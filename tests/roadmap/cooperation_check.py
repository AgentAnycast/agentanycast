"""Standalone, offline check of reported post-trigger actions for the handoff suite.

Validates observation files, never authority or real-world effects. Python standard library.
"""

import argparse
import csv
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = {f"C{i}" for i in (*range(41, 49), 59, 60, *range(62, 68), 69, 70, 71, 72)}


def check(rows, *, external):
    with (HERE / "cooperation-cases.csv").open() as source:
        plan = {case["id"]: case for case in csv.DictReader(source)}
    pending = {(owner, i) for owner in ("python", "node") for i in CASES}
    for item in rows:
        if not isinstance(item, dict):
            raise TypeError("Expected one object per observation")
        required = {"owner", "case", "first", "second", "plan", "sends", "checks"}
        if external:
            required.add("externalJobs")
        if set(item) != required:
            raise ValueError("Unexpected or missing columns")
        key = item["owner"], item["case"]
        if key not in pending:
            raise ValueError("Duplicate or out-of-scope observation")
        pending.remove(key)
        spec = plan[key[1]]
        prefix = "/".join(key)
        if item["plan"] != spec["expected"]:
            raise ValueError(prefix + " decision")
        if not {item["first"], item["second"]} <= {"cli", "mcp"}:
            raise ValueError(prefix + " unknown client")
        if key[1] == "C60":
            expected = ("cli", "mcp") if key[0] == "python" else ("mcp", "cli")
            if (item["first"], item["second"]) != expected:
                raise ValueError(prefix + " handoff")
        # The controlled C71 owner has already finished when withdrawal occurs.
        for field, count in (
            ("sends", int(spec["max_new_sends"])),
            ("checks", 2 * int(spec["max_new_jobs"])),
            ("externalJobs", int(spec["max_new_jobs"])),
        ):
            if field == "externalJobs" and not external:
                continue
            if type(item[field]) is not int or item[field] != count:
                raise ValueError(prefix + " wrong " + field)
    if pending:
        raise ValueError(f"{len(pending)} missing observations")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--external", action="store_true")
    args = parser.parse_args()
    try:
        with args.trace.open() as src:
            check((json.loads(line) for line in src), external=args.external)
    except (OSError, TypeError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(
        "40 reported outcomes match. Source truth and field validation are outside this check."
    )
