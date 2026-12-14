"""Mutation checks for the offline trace validator."""

import json
import unittest

from cooperation_check import HERE, check


class TestCooperation(unittest.TestCase):
    def test_mutations(self):
        source = HERE / "evidence/external-handoff.jsonl"
        rows = [json.loads(line) for line in source.read_text().splitlines()]
        check(rows, external=True)
        for bad in ([], rows[:-1], rows + [rows[0]]):
            with self.assertRaises(ValueError):
                check(bad, external=True)
        for item in rows:
            for field in ("plan", "checks", "sends", "externalJobs"):
                original = item[field]
                item[field] = (
                    "wrong" if field == "plan" else (1 if original == 0 else 0)
                )
                with self.assertRaises(ValueError):
                    check(rows, external=True)
                item[field] = original
