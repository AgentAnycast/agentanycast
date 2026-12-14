import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from release_knowledge import ReleaseKnowledge, read_lock


class Knowledge(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def lock(self, name, text):
        path = self.root / name
        path.write_text(text)
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def test_scoped_answer(self):
        left = self.lock("a", "project_name==1 --hash=sha256:" + "a" * 64)
        right = self.lock("b", "Project-Name==1 --hash=sha256:" + "b" * 64)
        restricted = ReleaseKnowledge(left, right)
        self.assertIsNone(restricted.report("differences"))
        self.assertIsNone(restricted.report("/private/file"))
        counts = restricted.report("counts")
        self.assertEqual(counts["counts"]["sameVersionDifferentHash"], 1)
        self.assertNotIn("project", json.dumps(counts))
        public = ReleaseKnowledge(left, right, disclose_names=True)
        self.assertNotEqual(public.snapshot, restricted.snapshot)
        report = public.report("differences")
        self.assertEqual(report["packages"]["sameVersionDifferentHash"], ["project-name"])
        self.assertNotIn("a" * 64, json.dumps(report))
        self.assertNotIn(str(self.root), json.dumps(report))
        self.assertTrue(ReleaseKnowledge(left, left).report("counts")["samePinsAndHashes"])

    def test_invalid_data(self):
        line = "pkg==1 --hash=sha256:" + "c" * 64
        for text in ("", "pkg>=1", line + "\n" + line, line + "\n--extra-index-url private"):
            with self.assertRaises(ValueError):
                read_lock(*self.lock("sample", text))
        with self.assertRaises(ValueError):
            read_lock(self.lock("sample", line)[0], "0" * 64)
