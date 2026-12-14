"""Field delivery should never collect unlisted state or overwrite an existing archive."""

import hashlib
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from build_field_kit import build


class FieldKit(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.output = self.root / "kit.tar.gz"
        self.bundle = self.root / "preview"
        (self.bundle / "bin").mkdir(parents=True)
        (self.bundle / "wheels").mkdir()
        self.seal(b"original")

    def seal(self, wheel):
        lines = []
        lock = (
            b"sample==1 --hash=sha256:" + hashlib.sha256(b"original").hexdigest().encode() + b"\n"
        )
        assets = {"requirements.txt": lock, "wheels/sample-1-py3-none-any.whl": wheel}
        for name in (
            "bin/agentanycastd",
            "bin/agentanycast-relay",
            "prepare.py",
            *assets,
        ):
            data = assets.get(name, name.encode())
            (self.bundle / name).write_bytes(data)
            lines.append(hashlib.sha256(data).hexdigest() + "  " + name)
        manifest = ("\n".join(lines) + "\n").encode()
        (self.bundle / "SHA256SUMS").write_bytes(manifest)
        self.expected = hashlib.sha256(manifest).hexdigest()

    def test_resealed_with_other_platform_wheel(self):
        self.seal(b"different platform")
        with self.assertRaisesRegex(ValueError, "Dependency lock"):
            build(self.bundle, self.expected, self.output)
        self.assertFalse(self.output.exists())

    def test_reproducible_and_create_only(self):
        first = build(self.bundle, self.expected, self.output)
        second = build(self.bundle, self.expected, self.root / "copy.tar.gz")
        self.assertEqual(first["sha256"], second["sha256"])
        with tarfile.open(self.output) as archive:
            self.assertTrue(all(m.isfile() for m in archive))
            node = archive.getmember("agentanycast-field/preview/bin/agentanycastd")
            self.assertEqual(node.mode, 0o755)
            for item in (
                "START.md",
                "paired.py",
                "paired_tools.py",
                "licenses/agentanycast-mcp.txt",
            ):
                self.assertIn("agentanycast-field/" + item, archive.getnames())
        with self.assertRaises(ValueError):
            build(self.bundle, self.expected, self.output)

    def test_no_partial_archive_on_mismatch_or_unlisted_state(self):
        with self.assertRaises(ValueError):
            build(self.bundle, "0" * 64, self.output)
        secret = self.bundle / "private.key"
        secret.write_bytes(b"not for distribution")
        with self.assertRaises(ValueError):
            build(self.bundle, self.expected, self.output)
        secret.unlink()
        file = self.bundle / "prepare.py"
        file.write_bytes(b"edited")
        with self.assertRaises(ValueError):
            build(self.bundle, self.expected, self.output)
        file.unlink()
        file.symlink_to(self.bundle / "requirements.txt")
        with self.assertRaises(ValueError):
            build(self.bundle, self.expected, self.output)
        self.assertFalse(self.output.exists())
