"""Upload errors should say which file needs attention, without dumping the response."""

import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import lean_guard


class PrivateUploadErrorTests(unittest.TestCase):
    def failure(self, payload, status=422):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        url = "https://example.invalid/upload"
        error = urllib.error.HTTPError(url, status, "failed", {}, io.BytesIO(raw))
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            lean_guard.urllib.request, "build_opener"
        ) as build:
            bundle = Path(tmp) / "submission.bundle.gz"
            bundle.write_bytes(b"test")
            build.return_value.open.side_effect = error
            with self.assertRaises(SystemExit) as exc:
                lean_guard.upload_private_bundle(url, "test-ticket", bundle)
            build.return_value.open.assert_called_once()
        return str(exc.exception)

    def test_guard_message_printed_once(self):
        reason = "Example.lean: import Example.Helper is not allowed"
        result = self.failure({
            "error": "static_guard_failed", "message": reason,
            "details": [reason], "unrelated": "not-for-output",
        })
        self.assertIn("Private bundle upload failed (422): static_guard_failed", result)
        self.assertEqual(result.count(reason), 1)
        self.assertNotIn("not-for-output", result)

    def test_guard_details_without_message(self):
        result = self.failure({
            "error": "static_guard_failed",
            "details": ["A.lean: bad import", "B.lean: bad option", {"other": 1}],
        })
        self.assertIn("A.lean: bad import", result)
        self.assertIn("B.lean: bad option", result)
        self.assertNotIn("other", result)

    def test_guard_diagnostic_is_bounded_and_single_line(self):
        result = self.failure({
            "error": "static_guard_failed",
            "message": "Example.lean: invalid\ntest-ticket\x1b" + "x" * 4096,
            "details": ["unused" * 900],
        })
        self.assertIn("Example.lean: invalid", result)
        self.assertNotIn("test-ticket", result)
        self.assertNotIn("\n", result)
        self.assertNotIn("\x1b", result)
        self.assertLess(len(result), 2200)

    def test_unchanged_fallbacks(self):
        base = "Private bundle upload failed"
        self.assertEqual(self.failure(b"not json"), f"{base} (422): HTTP 422")
        self.assertEqual(self.failure({"error": "static_guard_failed"}),
                         f"{base} (422): static_guard_failed")
        self.assertEqual(self.failure({"error": "unavailable", "message": "internal"}, 503),
                         f"{base} (503): unavailable")
