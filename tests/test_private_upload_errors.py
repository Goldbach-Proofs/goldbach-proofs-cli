"""Upload errors should say which file needs attention, without dumping the response."""

import gzip
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import lean_guard


class PrivateUploadErrorTests(unittest.TestCase):
    def failure(self, payload, status=422, *, compressed=False):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        url = "https://example.invalid/upload"
        headers = {"Content-Encoding": "gzip"} if compressed else {}
        error = urllib.error.HTTPError(url, status, "failed", headers, io.BytesIO(gzip.compress(raw) if compressed else raw))
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            lean_guard.urllib.request, "build_opener"
        ) as build:
            bundle = Path(tmp) / "submission.bundle.gz"
            bundle.write_bytes(b"test")
            build.return_value.open.side_effect = error
            with self.assertRaises(SystemExit) as exc:
                lean_guard.upload_private_bundle(url, "test-ticket", bundle)
            build.return_value.open.assert_called_once()
        self.assertTrue(error.closed)
        return str(exc.exception)

    def test_upload_decodes_compressed_refusal(self):
        message = self.failure({"error": "static_guard_failed", "message": "Task.lean: wrong import"}, compressed=True)
        self.assertIn("Task.lean: wrong import", message)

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

    def test_oversized_guard_response_reports_truncation_with_bounded_read(self):
        details = [f"Example.lean: import Unknown.Mod{i:03d} is not allowed" for i in range(1600)]
        payload = json.dumps({
            "error": "static_guard_failed",
            "message": "; ".join(details),
            "details": details,
        }).encode()
        self.assertGreater(len(payload), 64 * 1024)
        class CountingBytesIO(io.BytesIO):
            def __init__(self, data):
                super().__init__(data)
                self.bytes_read = 0

            def read(self, size=-1):
                chunk = super().read(size)
                self.bytes_read += len(chunk)
                return chunk

        stream = CountingBytesIO(payload)
        error = urllib.error.HTTPError("https://example.invalid/upload", 422, "failed", {}, stream)
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            lean_guard.urllib.request, "build_opener"
        ) as build:
            bundle = Path(tmp) / "submission.bundle.gz"
            bundle.write_bytes(b"test")
            build.return_value.open.side_effect = error
            with self.assertRaises(SystemExit) as exc:
                lean_guard.upload_private_bundle("https://example.invalid/upload", "test-ticket", bundle)
        self.assertTrue(error.closed)
        self.assertEqual(stream.bytes_read, 64 * 1024 + 1)
        self.assertEqual(
            str(exc.exception),
            "Private bundle upload failed (422): HTTP 422 (error response exceeded 64 KiB and was truncated)",
        )

    def test_exact_limit_guard_response_is_still_parsed(self):
        prefix = '{"error":"static_guard_failed","message":"Example.lean: bad import","pad":"'
        suffix = '"}'
        pad_len = 64 * 1024 - len(prefix) - len(suffix)
        payload = (prefix + ("a" * pad_len) + suffix).encode()
        self.assertEqual(len(payload), 64 * 1024)
        result = self.failure(payload)
        self.assertEqual(
            result,
            "Private bundle upload failed (422): static_guard_failed: Example.lean: bad import",
        )

    def test_unchanged_fallbacks(self):
        base = "Private bundle upload failed"
        self.assertEqual(self.failure(b"not json"), f"{base} (422): HTTP 422")
        self.assertEqual(self.failure({"error": "static_guard_failed"}),
                         f"{base} (422): static_guard_failed")
        self.assertEqual(self.failure({"error": "unavailable", "message": "internal"}, 503),
                         f"{base} (503): unavailable")
