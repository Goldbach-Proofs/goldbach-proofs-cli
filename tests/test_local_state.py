"""Atomic replacements in local auth, submission and lease stores."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import config


class StateWriteTests(unittest.TestCase):
    def test_receipts_cannot_be_replayed_at_a_different_site(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "lease.json"
            state = {"gap": {"id": "L-erdos-demo"}, "site": "https://test.invalid", "token": "private"}
            config.save(path, state)
            with patch.object(config, "SITE", "https://other.invalid"), self.assertRaisesRegex(SystemExit, "another site"):
                config.load_lease(path)
            with patch.object(config, "SITE", "https://test.invalid"):
                self.assertEqual(config.load_lease(path), state)

    def test_generated_cut_desk_slug_may_include_digits(self):
        self.assertEqual(config.infer_problem_for_gap("L-desk-123-cut-" + "a" * 24, None), "desk-123")

    def test_windows_rename_contention_does_not_discard_the_receipt(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "submission.json"
            config.save(path, {"id": "first"})
            replace = os.replace
            error = PermissionError("transient file lock")
            error.winerror = 5
            attempts = []

            def rename(src, dst):
                self.assertEqual(json.loads(path.read_text()), {"id": "first"})
                attempts.append(src)
                if len(attempts) < 3:
                    raise error
                return replace(src, dst)

            with patch.object(config.os, "replace", rename), patch.object(config.time, "sleep") as pause:
                config.save(path, {"id": "second"})
            self.assertEqual(pause.call_count, 2)
            self.assertEqual(len(set(attempts)), 1)
            self.assertEqual(json.loads(path.read_text()), {"id": "second"})
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_persistent_or_unrelated_errors_keep_the_old_receipt_and_stop(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "submission.json"
            config.save(path, {"id": "confirmed"})
            for code, tries in ((32, 5), (None, 1)):
                error = PermissionError("persistent")
                if code:
                    error.winerror = code
                with patch.object(config.os, "replace", side_effect=error) as rename, patch.object(
                    config.time, "sleep"
                ), self.assertRaises(PermissionError):
                    config.save(path, {"id": "replacement"})
                self.assertEqual(rename.call_count, tries)
                self.assertEqual(json.loads(path.read_text()), {"id": "confirmed"})
                self.assertEqual(list(path.parent.iterdir()), [path])
