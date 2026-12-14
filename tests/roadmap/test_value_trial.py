"""Local accounting tests use an artificial clock and never collect adoption evidence."""

import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from value_trial import change, initialize, joint_report, owner_export, report


class Trial(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        initialize(self.db)

    def update(self, now, action, **values):
        change(self.db, SimpleNamespace(action=action, **values), now)

    def run_task(self, key, route, elapsed, outcome="adopted", comparable=True):
        self.update(0, "start", task=key, route=route, phase="handoff")
        self.update(elapsed, "finish", outcome=outcome, evidence="local", comparable=comparable)

    def test_separate_wait_setup_and_recovery(self):
        self.update(0, "start", task="one", route="existing", phase="setup")
        for when, phase in [(40, "handoff"), (50, "wait"), (150, "pause"), (220, "recovery")]:
            self.update(when, "phase", phase=phase)
        self.assertEqual(report(self.db, 225)["runs"][0]["activeSeconds"], 15)
        self.update(226, "finish", outcome="failed", evidence="interrupted", comparable=False)
        result = report(self.db, 300)["runs"][0]
        self.assertEqual(result["activeSeconds"], 16)
        self.assertEqual(result["seconds"]["wait"], 100)
        self.assertEqual(result["seconds"]["setup"], 40)

    def test_two_controls_keep_failures_and_partial_trials_visible(self):
        for key in ["a", "b", "c"]:
            self.run_task(key, "manual", 100)
            self.run_task(key, "agentanycast", 70)
            self.run_task(key, "existing", 50, comparable=key != "c")
        self.run_task("d", "manual", 10)
        self.run_task("d", "agentanycast", 1, outcome="abandoned")
        result = report(self.db, 100)
        self.assertEqual(result["adoptedTasks"], 3)
        self.assertEqual(len(result["adoptedStartDates"]), 1)
        comparison = result["comparisons"]
        self.assertEqual(comparison["manual"]["reductionPct"], 30)
        self.assertEqual(comparison["manual"]["excludedOrIncomplete"], ["d"])
        self.assertEqual(comparison["existing"]["savedSeconds"], -20)
        self.assertIsNone(comparison["existing"]["reductionPct"])

    def test_setup_and_unsuccessful_work_remain_visible_outside_paired_savings(self):
        self.update(0, "start", task="one", route="agentanycast", phase="setup")
        self.update(90, "phase", phase="handoff")
        self.update(110, "finish", outcome="adopted", evidence="fix", comparable=True)
        self.run_task("one", "existing", 10)
        self.run_task("two", "agentanycast", 40, outcome="failed")
        self.run_task("three", "agentanycast", 30, outcome="rejected")
        self.run_task("four", "agentanycast", 20, outcome="abandoned")
        self.update(120, "start", task="five", route="agentanycast", phase="handoff")
        result = report(self.db, 200)
        cost = result["completedCostsByRoute"]["agentanycast"]
        self.assertEqual(cost["setupSeconds"], 90)
        self.assertEqual(cost["activeSeconds"], 110)
        self.assertEqual(cost["nonAdoptedActiveSeconds"], 90)
        self.assertEqual(cost["inProgress"], 1)
        self.assertEqual(
            cost["outcomes"], {"adopted": 1, "failed": 1, "rejected": 1, "abandoned": 1}
        )
        self.assertEqual(result["comparisons"]["existing"]["savedSecondsByTask"], {"one": -10})

    def test_no_overwrite_or_double_counting(self):
        self.run_task("a", "manual", 2)
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_task("a", "manual", 1)
        self.update(10, "start", task="b", route="manual", phase="handoff")
        with self.assertRaises(ValueError):
            self.run_task("c", "existing", 1)
        with self.assertRaises(ValueError):
            self.update(5, "phase", phase="wait")
        self.assertEqual(len(report(self.db, 11)["runs"]), 2)

    def test_local_savings_can_shift_work_to_owner(self):
        for key in ["a", "b", "c"]:
            self.run_task(key, "manual", 100)
            self.run_task(key, "agentanycast", 50)
        snapshot = report(self.db, 100)
        tasks = ["a", "b", "c"]
        data = owner_export(snapshot, tasks)
        for row in data["runs"]:
            row["seconds"]["handoff"] = 10 if row["route"] == "manual" else 70
            row["seconds"].update(wait=200, setup=20, recovery=5)
        result = joint_report(snapshot, data, tasks)
        self.assertEqual(snapshot["comparisons"]["manual"]["reductionPct"], 50)
        combined = result["comparisons"]["manual"]
        self.assertEqual(combined["savedSecondsByTask"], dict.fromkeys(tasks, -10))
        self.assertEqual(combined["reductionPct"], -8.7)
        totals = result["costsByRoute"]["agentanycast"]
        self.assertEqual(totals["knownActiveSeconds"], 375)
        self.assertEqual(totals["knownCompletedSeconds"]["setup"], 60)
        self.assertEqual(totals["knownCompletedSeconds"]["wait"], 600)

    def test_missing_failed_unfinished_and_disputed_work(self):
        tasks = ["a", "b", "c", "d"]
        for key in tasks:
            self.run_task(key, "existing", 30)
            self.run_task(key, "agentanycast", 10)
        snapshot = report(self.db, 40)
        data = owner_export(snapshot, tasks)
        data["runs"].pop()
        data["runs"][1]["outcome"] = "failed"
        data["runs"][3]["outcome"] = None
        data["runs"][5]["comparable"] = False
        result = joint_report(snapshot, data, tasks)
        self.assertEqual(result["comparisons"]["existing"]["pairs"], 0)
        self.assertIsNone(result["comparisons"]["existing"]["reductionPct"])
        totals = result["costsByRoute"]["agentanycast"]
        self.assertEqual(totals["incomplete"], ["b", "d"])
        self.assertEqual(totals["excludedActiveSeconds"], 60)
        self.assertEqual(
            [r["excluded"] for r in result["runs"] if r["excluded"]],
            [["owner:failed"], ["owner:unfinished"], ["owner:not-comparable"], ["owner:missing"]],
        )

    def test_export_minimizes_disclosure_and_validates_input(self):
        self.run_task("a", "existing", 30)
        self.run_task("private", "manual", 20)
        snapshot = report(self.db, 50)
        data = owner_export(snapshot, ["a"])
        self.assertEqual(len(data["runs"]), 1)
        row = data["runs"][0]
        self.assertEqual(set(row), {"task", "route", "outcome", "comparable", "seconds"})
        self.assertNotIn("pause", row["seconds"])
        for tasks in [["a", "a"], ["unknown"]]:
            with self.assertRaises(ValueError):
                owner_export(snapshot, tasks)
        for bad in [
            snapshot,
            {},
            {**data, "runs": [row, row]},
            owner_export(snapshot, ["private"]),
        ]:
            with self.assertRaises(ValueError):
                joint_report(snapshot, bad, ["a"])
        for duration in [-1, True, float("nan"), float("inf"), "0"]:
            row["seconds"]["setup"] = duration
            with self.assertRaises(ValueError):
                joint_report(snapshot, data, ["a"])

    def test_median_savings_can_hide_setup_and_failure_costs(self):
        tasks = ["a", "b", "c"]
        for task in tasks:
            self.run_task(task, "manual", 100)
            self.run_task(task, "agentanycast", 70)
        snapshot = report(self.db, 110)
        owner = owner_export(snapshot, tasks)
        owner["runs"][1]["seconds"].update(setup=200, wait=300)
        joint = joint_report(snapshot, owner, tasks)
        comparison = joint["comparisons"]["manual"]
        self.assertEqual(comparison["reductionPct"], 30)
        self.assertEqual(comparison["cohortEffortDifferenceSeconds"], -20)
        self.assertEqual(joint["costsByRoute"]["agentanycast"]["cohortEffortSeconds"], 620)
        self.assertIsNone(joint["costsByRoute"]["existing"]["cohortEffortSeconds"])
        owner["runs"][1]["outcome"] = "failed"
        failed = joint_report(snapshot, owner, tasks)
        self.assertEqual(failed["costsByRoute"]["agentanycast"]["cohortEffortSeconds"], 620)
        self.assertIsNone(failed["comparisons"]["manual"]["cohortEffortDifferenceSeconds"])
        owner["runs"].pop()
        partial = joint_report(snapshot, owner, tasks)
        self.assertIsNone(partial["costsByRoute"]["agentanycast"]["cohortEffortSeconds"])

    def test_missing_route_on_both_sides_is_not_zero_effort(self):
        self.run_task("a", "existing", 10)
        self.run_task("b", "agentanycast", 0)
        tasks = ["a", "b"]
        snapshot = report(self.db, 100)
        joint = joint_report(snapshot, owner_export(snapshot, tasks), tasks)
        for costs in (snapshot["completedCostsByRoute"], joint["costsByRoute"]):
            self.assertEqual(costs["agentanycast"]["missingTasks"], ["a"])
            self.assertIsNone(costs["agentanycast"]["cohortEffortSeconds"])

    def test_only_start_can_create_a_database(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "my #trial.db"
            cmd = [sys.executable, str(Path(__file__).with_name("value_trial.py")), str(path)]
            for args in [["report"], ["phase", "wait"], ["finish", "abandoned", "missing"]]:
                failed = subprocess.run(cmd + args, check=False, capture_output=True)
                self.assertEqual(failed.returncode, 2)
                self.assertFalse(path.exists())
            subprocess.run(cmd + ["start", "a", "manual", "setup"], check=True, capture_output=True)
            before = path.read_bytes()
            subprocess.run(cmd + ["report"], check=True, capture_output=True)
            self.assertEqual(path.read_bytes(), before)
            subprocess.run(cmd + ["phase", "handoff"], check=True, capture_output=True)
            subprocess.run(cmd + ["finish", "failed", "x"], check=True, capture_output=True)
