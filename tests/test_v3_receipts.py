"""Do not report an unconfirmed target, receipt or final verdict as a success."""

import gzip
import io
import json
import tempfile
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from goldbach_cli import archive_submit, v3_control as v3


PREPARED = {
    "task": {"id": "L-erdos-demo", "statement": "True", "desk": "erdos"},
    "kind": "prove",
    "target_module": "Conjectures.Erdos.Demo",
    "target_file": "lean/Conjectures/Erdos/Demo.lean",
    "template": "theorem Conjectures.Erdos.Demo : True := by\n  sorry\n",
}


class ReceiptTests(unittest.TestCase):
    def test_mismatched_target_never_reads_or_sends_the_proof(self):
        client = Mock()
        for change in [
            {"task": {"id": "L-erdos-other"}}, {"kind": "refute"}, {"target_file": "../Demo.lean"},
            {"statement": "False"}, {"task": {**PREPARED["task"], "imports": "Mathlib"}},
        ]:
            client.reset_mock()
            client.request.return_value = {**PREPARED, **change}
            with self.subTest(change=change), patch.object(v3, "build_client", return_value=client), (
                patch.object(v3, "collect_submission_files", side_effect=AssertionError)
            ), self.assertRaisesRegex(SystemExit, "prepare"):
                v3.main(["submit", "L-erdos-demo", "test.lean", "--skip-preflight", "--token-usage", "0", "--task-time-ms", "0"])
            client.request.assert_called_once()

    def test_submit_uses_receipt_id_even_when_history_cannot_be_saved(self):
        client = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "proof.lean"
            src.write_text("theorem Conjectures.Erdos.Demo : True := trivial\n", encoding="utf-8", newline="\n")
            out, err = io.StringIO(), io.StringIO()
            client.request.side_effect = [PREPARED, {}, {"submission_id": "sub_abc"}]
            with patch.object(v3, "build_client", return_value=client), (
                patch.object(v3, "record_local_submission", side_effect=PermissionError)
            ), redirect_stdout(out), redirect_stderr(err):
                v3.main(["submit", "L-erdos-demo", str(src), "--token-usage", "0", "--task-time-ms", "0"])
            self.assertEqual(json.loads(out.getvalue())["submission_id"], "sub_abc")
            self.assertIn("v3 status sub_abc", err.getvalue())
            self.assertEqual(client.request.call_count, 3)

    def test_ambiguous_success_response_is_not_a_receipt(self):
        for reply in ({}, {"error": "queued"}, {"submission_id": None}, {"submission_id": "../wrong"},
                      {"submitted": False, "submission_id": "sub_bad"}):
            with self.subTest(reply=reply), self.assertRaisesRegex(SystemExit, "before submitting again"):
                v3.validate_submission_receipt(reply)

    def test_path_client_decodes_gzip_and_does_not_echo_error_pages_or_credentials(self):
        req = urllib.request.Request("http://localhost/api/v1/submissions", method="POST",
                                     headers={"Authorization": "Bearer secret-value"})
        response = io.BytesIO(gzip.compress(b'{"submission_id":"sub_123"}'))
        response.headers = {"Content-Encoding": "gzip"}
        with patch.object(urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = response
            self.assertEqual(archive_submit._open_v3_json(req, 1, submitting=True)[1]["submission_id"], "sub_123")
        for code, body in ((200, b"<html>private-page</html>"), (502, b"<html>private-page</html>"),
                           (401, b'{"error":"refused","message":"secret-value"}')):
            with self.subTest(code=code), patch.object(urllib.request, "build_opener") as opener:
                attempt = opener.return_value.open
                if code == 200:
                    attempt.return_value = io.BytesIO(body)
                else:
                    attempt.side_effect = urllib.error.HTTPError(req.full_url, code, "failure", {}, io.BytesIO(body))
                with self.assertRaises(SystemExit) as error:
                    archive_submit._open_v3_json(req, 1, submitting=True)
                self.assertNotIn("private-page", str(error.exception))
                self.assertNotIn("secret-value", str(error.exception))
                if code != 401:
                    self.assertIn("status", str(error.exception))
                attempt.assert_called_once()

    def test_unknown_or_unrelated_state_stops_waiting_immediately(self):
        for result in ({}, {"state": "future"}, {"state": "accepted", "id": "different"},
                       {"state": "running", "job": ["invalid"]}):
            client = Mock()
            client.request.return_value = result
            with self.subTest(result=result), patch.object(v3.time, "sleep", side_effect=AssertionError), (
                self.assertRaisesRegex(v3.ApiError, "invalid_status")
            ):
                v3._wait_submission(client, "sub_test")
            client.request.assert_called_once()

    def test_poll_interval_must_be_positive_and_finite_before_submit(self):
        with patch.object(v3, "build_client", side_effect=AssertionError), redirect_stderr(io.StringIO()):
            for raw in ("-1", "0", "nan", "inf"):
                with self.subTest(value=raw), self.assertRaises(SystemExit) as failure:
                    v3.main(["submit", "L-erdos-demo", "proof.lean", "--wait", "--poll-interval", raw])
                self.assertEqual(failure.exception.code, 2)

    def test_status_wait_preserves_rejection_details_with_nonzero_exit(self):
        with patch.object(v3, "build_client") as build, redirect_stdout(io.StringIO()) as out:
            build.return_value.request.return_value = {"state": "rejected", "diagnostic": "Lean error"}
            with self.assertRaises(SystemExit) as failure:
                v3.main(["status", "sub_1", "--wait", "--json"])
            self.assertEqual(failure.exception.code, 2)
            self.assertEqual(json.loads(out.getvalue())["diagnostic"], "Lean error")
