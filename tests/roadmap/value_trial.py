"""Local timer and optional two-operator cost comparison. No prompts or tokens are captured."""

import argparse
import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from statistics import median

ROUTES = ("manual", "existing", "agentanycast")
PHASES = ("setup", "handoff", "recovery", "wait", "pause")
OUTCOMES = ("adopted", "rejected", "failed", "abandoned")


def initialize(db):
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            task TEXT, route TEXT, day TEXT, phase TEXT, started REAL,
            outcome TEXT, evidence TEXT, comparable INTEGER,
            PRIMARY KEY(task, route)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_timer ON runs((1)) WHERE outcome IS NULL;
        CREATE TABLE IF NOT EXISTS intervals (
            task TEXT, route TEXT, phase TEXT, seconds REAL
        );
    """)


def change(db, args, now):
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT * FROM runs WHERE outcome IS NULL").fetchone()
        if args.action == "start":
            if current:
                raise ValueError("Finish the current run first")
            db.execute(
                "INSERT INTO runs(task,route,day,phase,started) VALUES(?,?,?,?,?)",
                (
                    args.task,
                    args.route,
                    datetime.fromtimestamp(now).date().isoformat(),
                    args.phase,
                    now,
                ),
            )
            return
        if not current:
            raise ValueError("Start a run first")
        if now < current["started"]:
            raise ValueError("Clock moved backwards, check the local time")
        db.execute(
            "INSERT INTO intervals VALUES(?,?,?,?)",
            (current["task"], current["route"], current["phase"], now - current["started"]),
        )
        if args.action == "phase":
            db.execute(
                "UPDATE runs SET phase=?, started=? WHERE outcome IS NULL", (args.phase, now)
            )
        else:
            db.execute(
                "UPDATE runs SET phase=NULL, outcome=?, evidence=?, comparable=? "
                "WHERE outcome IS NULL",
                (args.outcome, args.evidence, args.comparable),
            )


def report(db, now):
    db.execute("BEGIN")
    try:
        runs = [dict(row) for row in db.execute("SELECT * FROM runs ORDER BY rowid")]
        totals = {}
        for row in db.execute("SELECT * FROM intervals"):
            key = row["task"], row["route"]
            seconds = totals.setdefault(key, dict.fromkeys(PHASES, 0.0))
            seconds[row["phase"]] += row["seconds"]
    finally:
        db.rollback()
    pairs = {}
    for run in runs:
        key = run["task"], run["route"]
        seconds = totals.get(key, dict.fromkeys(PHASES, 0.0))
        if run["phase"]:
            seconds[run["phase"]] += max(0, now - run["started"])
        run["seconds"] = {name: round(value, 2) for name, value in seconds.items()}
        run["activeSeconds"] = round(seconds["handoff"] + seconds["recovery"], 2)
        run["effortSeconds"] = round(run["activeSeconds"] + run["seconds"]["setup"], 2)
        pairs.setdefault(run["task"], {})[run["route"]] = run

    # Include setup and unsuccessful attempts even when excluded from the paired medians.
    costs = {}
    for route in ROUTES:
        rows = [r for r in runs if r["route"] == route]
        closed = [r for r in rows if r["outcome"]]
        costs[route] = {
            "outcomes": {name: sum(r["outcome"] == name for r in closed) for name in OUTCOMES},
            "inProgress": len(rows) - len(closed),
            "setupSeconds": round(sum(r["seconds"]["setup"] for r in closed), 2),
            "activeSeconds": round(sum(r["activeSeconds"] for r in closed), 2),
            "nonAdoptedActiveSeconds": round(
                sum(r["activeSeconds"] for r in closed if r["outcome"] != "adopted"), 2
            ),
        }

    add_cohort_costs(costs, pairs)
    adopted = [r for r in runs if r["route"] == "agentanycast" and r["outcome"] == "adopted"]
    return {
        "runs": runs,
        "adoptedTasks": len(adopted),
        "adoptedStartDates": sorted({r["day"] for r in adopted}),
        "completedCostsByRoute": costs,
        "comparisons": compare(pairs),
    }


def add_cohort_costs(totals, pairs):
    for route, cost in totals.items():
        missing = sorted(task for task, routes in pairs.items() if route not in routes)
        cost["missingTasks"] = missing
        incomplete = cost.get("inProgress") or cost.get("incomplete")
        cost["cohortEffortSeconds"] = (
            None
            if not pairs or missing or incomplete
            else round(sum(routes[route]["effortSeconds"] for routes in pairs.values()), 2)
        )


def compare(pairs):
    comparisons = {}
    for baseline in ROUTES[:-1]:
        usable = []
        excluded = []
        differences = {}
        for task, routes in pairs.items():
            rows = routes.get(baseline), routes.get("agentanycast")
            if all(r and r["outcome"] == "adopted" and r["comparable"] for r in rows):
                before, after = (r["activeSeconds"] for r in rows)
                usable.append((before, after))
                differences[task] = round(before - after, 2)
            else:
                excluded.append(task)
        result = {"pairs": len(usable), "excludedOrIncomplete": excluded, "reductionPct": None}
        result["savedSecondsByTask"] = differences
        if usable:
            before, after = (median(column) for column in zip(*usable, strict=True))
            result.update(
                baselineMedian=before,
                agentanycastMedian=after,
                savedSeconds=round(before - after, 2),
            )
            if len(usable) >= 3 and before > 0:
                result["reductionPct"] = round(100 * (before - after) / before, 2)
        # Medians describe a successful pair, not the price of the whole trial.
        # Only compare the full cohort if the two routes delivered equivalent work.
        result["cohortEffortDifferenceSeconds"] = None
        if pairs and not excluded:
            result["cohortEffortDifferenceSeconds"] = round(
                sum(
                    routes[baseline]["effortSeconds"] - routes["agentanycast"]["effortSeconds"]
                    for routes in pairs.values()
                ),
                2,
            )
        comparisons[baseline] = result
    return comparisons


# Exchange only explicitly selected codes, outcomes and person-time. In particular,
# local evidence references, absolute timestamps and pause intervals stay local.
COST_PHASES = ("setup", "handoff", "recovery", "wait")


def selected(snapshot, tasks):
    if len(set(tasks)) != len(tasks):
        raise ValueError("Duplicate task selection")
    rows = []
    for run in snapshot["runs"]:
        if run["task"] in tasks:
            rows.append(
                {
                    "task": run["task"],
                    "route": run["route"],
                    "outcome": run["outcome"],
                    "comparable": bool(run["comparable"]),
                    "seconds": {p: run["seconds"][p] for p in COST_PHASES},
                }
            )
    return rows


def owner_export(snapshot, tasks):
    rows = selected(snapshot, tasks)
    if set(tasks) != {row["task"] for row in rows}:
        raise ValueError("Unknown owner task. Export only recorded tasks")
    return {"format": "owner-costs-v1", "runs": rows}


def owner_rows(data, tasks):
    if (
        not isinstance(data, dict)
        or set(data) != {"format", "runs"}
        or data["format"] != "owner-costs-v1"
        or not isinstance(data["runs"], list)
    ):
        raise ValueError("Expected an owner-costs-v1 export")
    result = {}
    for row in data["runs"]:
        if (
            not isinstance(row, dict)
            or set(row) != {"task", "route", "outcome", "comparable", "seconds"}
            or row["task"] not in tasks
            or row["route"] not in ROUTES
            or row["outcome"] not in (*OUTCOMES, None)
            or not isinstance(row["comparable"], bool)
        ):
            raise ValueError("Invalid or unselected owner run")
        times = row["seconds"]
        if (
            not isinstance(times, dict)
            or set(times) != set(COST_PHASES)
            or any(type(v) not in (int, float) or not 0 <= v <= 1e12 for v in times.values())
        ):
            raise ValueError("Invalid owner duration")
        key = row["task"], row["route"]
        if key in result:
            raise ValueError("Duplicate owner run")
        result[key] = row
    return result


def joint_report(snapshot, data, tasks):
    caller = {(r["task"], r["route"]): r for r in selected(snapshot, tasks)}
    owner = owner_rows(data, tasks)
    if set(tasks) != {task for task, _ in caller.keys() | owner.keys()}:
        raise ValueError("Task missing from both records")
    pairs = {}
    runs = []
    for task, route in sorted(caller.keys() | owner.keys()):
        sides = {"caller": caller.get((task, route)), "owner": owner.get((task, route))}
        issues = []
        for role, row in sides.items():
            if not row:
                issues.append(role + ":missing")
            elif not row["outcome"]:
                issues.append(role + ":unfinished")
            elif row["outcome"] != "adopted":
                issues.append(role + ":" + row["outcome"])
            elif not row["comparable"]:
                issues.append(role + ":not-comparable")
        # Never impute a missing side as zero. Keep known costs visible even on failure.
        closed = [r for r in sides.values() if r and r["outcome"]]
        costs = {p: round(sum(r["seconds"][p] for r in closed), 2) for p in COST_PHASES}
        active = round(costs["handoff"] + costs["recovery"], 2)
        runs.append(
            {
                "task": task,
                "route": route,
                **sides,
                "excluded": issues,
                "knownCompletedSeconds": costs,
                "knownActiveSeconds": active,
            }
        )
        pairs.setdefault(task, {})[route] = {
            "outcome": "adopted" if not issues else None,
            "comparable": not issues,
            "activeSeconds": active,
            "effortSeconds": round(active + costs["setup"], 2),
        }
    totals = {}
    for route in ROUTES:
        rows = [r for r in runs if r["route"] == route]
        totals[route] = {
            "incomplete": [
                r["task"]
                for r in rows
                if any(not r[side] or not r[side]["outcome"] for side in ("caller", "owner"))
            ],
            "knownActiveSeconds": round(sum(r["knownActiveSeconds"] for r in rows), 2),
            "excludedActiveSeconds": round(
                sum(r["knownActiveSeconds"] for r in rows if r["excluded"]), 2
            ),
            "knownCompletedSeconds": {
                p: round(sum(r["knownCompletedSeconds"][p] for r in rows), 2) for p in COST_PHASES
            },
        }
    add_cohort_costs(totals, pairs)
    return {"runs": runs, "costsByRoute": totals, "comparisons": compare(pairs)}


def nonempty(text):
    if not text.strip():
        raise argparse.ArgumentTypeError("Supply a local task or evidence reference")
    return text.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    start = commands.add_parser("start")
    start.add_argument("task", type=nonempty)
    start.add_argument("route", choices=ROUTES)
    start.add_argument("phase", choices=PHASES)
    commands.add_parser("phase").add_argument("phase", choices=PHASES)
    finish = commands.add_parser("finish")
    finish.add_argument("outcome", choices=OUTCOMES)
    finish.add_argument("evidence", type=nonempty)
    finish.add_argument(
        "--comparable",
        action="store_true",
        help="Equivalent work, result quality and authorization confirmed",
    )
    commands.add_parser("report")
    export = commands.add_parser("export-owner", help="Print selected owner costs without evidence")
    export.add_argument("tasks", nargs="+", type=nonempty)
    joint = commands.add_parser("joint", help="Combine local caller costs with an owner export")
    joint.add_argument("owner", type=Path)
    joint.add_argument("tasks", nargs="+", type=nonempty)
    args = parser.parse_args()
    try:
        if args.action in ("report", "export-owner", "joint"):
            with closing(
                sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)
            ) as db:
                db.row_factory = sqlite3.Row
                snapshot = report(db, time.time())
            if args.action == "report":
                result = snapshot
            elif args.action == "export-owner":
                result = owner_export(snapshot, args.tasks)
            else:
                result = joint_report(snapshot, json.loads(args.owner.read_text()), args.tasks)
            print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
            return
        if args.action == "start":
            os.close(os.open(args.database, os.O_CREAT | os.O_WRONLY, 0o600))
        with closing(
            sqlite3.connect(args.database.resolve().as_uri() + "?mode=rw", uri=True)
        ) as db:
            if args.action == "start":
                initialize(db)
            else:
                db.row_factory = sqlite3.Row
            change(db, args, time.time())
            print(json.dumps(report(db, time.time()), indent=2, ensure_ascii=False))
    except (ValueError, sqlite3.Error, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
