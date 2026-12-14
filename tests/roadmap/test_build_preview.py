"""Test the offline manifest lifecycle without building platform binaries."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import build_preview


class Manifest(unittest.TestCase):
    def test_seal_before_probing_and_reject_any_changes(self):
        for linux in (True, False):
            for change in (None, "payload", "SHA256SUMS"):
                with self.subTest(linux=linux, change=change), TemporaryDirectory() as temp:
                    bundle = Path(temp)
                    (bundle / "payload").write_bytes(b"sample")

                    def check(path, *args, mutation=change):
                        saved = (path / "SHA256SUMS").read_text().splitlines()
                        self.assertEqual(saved, build_preview.inventory(path))
                        if mutation:
                            (path / mutation).write_bytes(b"changed")

                    name = "verify_isolated" if linux else "verify"
                    with patch.object(build_preview, name, side_effect=check) as probe:
                        if change:
                            with self.assertRaisesRegex(RuntimeError, "changed"):
                                build_preview.seal_and_verify(bundle, bundle, linux)
                        else:
                            build_preview.seal_and_verify(bundle, bundle, linux)
                        probe.assert_called_once()
