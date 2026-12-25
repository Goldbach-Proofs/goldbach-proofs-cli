"""Unit tests for ban reason surfacing and CI cancel diagnostics in CLI status/errors."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from contextlib import redirect_stdout
from unittest.mock import patch

from goldbach_cli import http_auth, submissions


def _http_error(status: int, payload: dict) -> urllib.error.HTTPError:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return urllib.error.HTTPError(
        url="https://www.goldbach.tech/api/desk/submit-direct",
        code=status,
        msg="Forbidden",
        hdrs={},
        fp=io.BytesIO(raw),
    )


class _FakeOpener:
    def __init__(self, exc: Exception):
        self._exc = exc

    def open(self, request, timeout=30):
        raise self._exc


class DeskBanErrorTests(unittest.TestCase):
    def test_account_banned_surfaces_reason_and_utc_expiry(self) -> None:
        err = _http_error(
            403,
            {
                "error": "account_banned",
                "reason": "未优化超大证明：请用 decide +kernel 并压缩 DAG 深度",
                "expires_at": 1797168401,
                "permanent": False,
            },
        )
        with patch("urllib.request.build_opener", return_value=_FakeOpener(err)):
            with self.assertRaises(http_auth.DeskRefusal) as ctx:
                http_auth.desk("submit-direct", {"gap": "L-test"}, token="tok")
        msg = str(ctx.exception)
        self.assertIn("account_banned", msg)
        self.assertIn("until 2026-12-13 13:26:41 UTC", msg)
        self.assertIn("decide +kernel", msg)
        self.assertEqual(ctx.exception.details["expires_at"], 1797168401)

    def test_account_banned_permanent_surfaces_permanent_and_reason(self) -> None:
        err = _http_error(
            403,
            {
                "error": "account_banned",
                "reason": "repeated abuse",
                "expires_at": None,
                "permanent": True,
            },
        )
        with patch("urllib.request.build_opener", return_value=_FakeOpener(err)):
            with self.assertRaises(http_auth.DeskRefusal) as ctx:
                http_auth.desk("claim", {"gap": "L-test"})
        msg = str(ctx.exception)
        self.assertIn("permanent", msg)
        self.assertIn("repeated abuse", msg)

    def test_generic_reason_fallback_surfaced(self) -> None:
        err = _http_error(409, {"error": "task_closed", "reason": "already proved in PR #10627"})
        with patch("urllib.request.build_opener", return_value=_FakeOpener(err)):
            with self.assertRaises(http_auth.DeskRefusal) as ctx:
                http_auth.desk("submit-direct", {"gap": "L-test"})
        self.assertIn("already proved in PR #10627", str(ctx.exception))


class DeskTaskClosedTests(unittest.TestCase):
    def refusal(self, action, details, *, status=409, reason="task_closed"):
        payload = {"error": reason, **details}
        with patch("urllib.request.build_opener") as opener:
            request = opener.return_value.open
            request.side_effect = _http_error(status, payload)
            with self.assertRaises(http_auth.DeskRefusal) as ctx:
                http_auth.desk(action, {"gap": "L-test"})
            request.assert_called_once()
        self.assertEqual(ctx.exception.status, status)
        self.assertEqual(ctx.exception.reason, reason)
        self.assertEqual(ctx.exception.details, payload)
        return str(ctx.exception)

    def test_known_closure_codes_explain_the_refusal(self):
        for action, details, hint in [
            ("prepare-task", {"task_closed_detail": "missing_opening"}, "no opening record"),
            ("claim", {"task_closed_detail": "statement_drift"}, "does not match"),
            ("display-renew", {"gap_status": "cut_inactive", "lease_released": True}, "no longer active"),
            ("display-renew", {"gap_status": "proved"}, "already proved"),
            ("display-register", {"gap_status": "statement_changed"}, "statement changed"),
            ("prepare-task", {"task_closed_detail": "closed"}, "lifecycle is closed"),
            ("prepare-task", {"task_closed_detail": "no_binding"}, "no active lifecycle binding"),
            ("display-renew", {"gap_status": "claims_closed"}, "claims are closed"),
            ("display-renew", {"gap_status": "refuted"}, "has been refuted"),
            ("display-renew", {"gap_status": "reward_window_closed"}, "reward window has closed"),
            ("claim", {"task_closed_detail": "no_binding", "gap_status": "proved"}, "no active lifecycle binding"),
            ("claim", {"task_closed_detail": "unrecognized", "gap_status": "proved"}, "already proved"),
        ]:
            with self.subTest(action=action, details=details):
                self.assertIn(hint, self.refusal(action, details))

    def test_explicit_diagnostics_take_priority(self):
        for details, expected in [
            ({"reason": "already resolved"}, "already resolved"),
            ({"message": "check the updated task"}, "check the updated task"),
            ({"reasons": {"L-test": "custom reason"}}, "L-test: custom reason"),
        ]:
            with self.subTest(details=details):
                text = self.refusal("prepare-task", {"gap_status": "proved", **details})
                self.assertEqual(text, f"Desk prepare-task failed (409): task_closed ({expected})")

    def test_no_guess_for_legacy_unknown_or_unrelated_responses(self):
        for details in [
            {}, {"task_closed_detail": "private detail"}, {"gap_status": ["proved"]},
            {"task_closed_detail": {"reason": "no_binding"}}, {"gap_status": "open"},
        ]:
            with self.subTest(details=details):
                self.assertEqual(self.refusal("prepare-task", details), "Desk prepare-task failed (409): task_closed")
        self.assertEqual(self.refusal("claim", {"gap_status": "proved"}, status=403),
                         "Desk claim failed (403): task_closed")
        self.assertEqual(self.refusal("claim", {"gap_status": "proved"}, reason="no_available_gap"),
                         "Desk claim failed (409): no_available_gap")


class ShowStatusDiagnosticsTests(unittest.TestCase):
    def _status_text(self, info, **kwargs):
        buf = io.StringIO()
        with patch.object(submissions, "poll_status", return_value=info) as poll, redirect_stdout(buf):
            submissions.show_status({"token": "tok"}, **kwargs)
        poll.assert_called_once()
        return buf.getvalue()

    def test_superseded_acceptance_keeps_verdict_and_labels_quote(self) -> None:
        for field in ("ci_stage", "release_reason"):
            with self.subTest(field=field):
                out = self._status_text({
                    "gap": "L-test", "kind": "prove", "state": "accepted",
                    "verdict": "ACCEPTED", "points": 42, field: "superseded",
                })
                self.assertIn("State:      accepted (ACCEPTED)", out)
                self.assertIn("Quoted points: 42", out)
                self.assertIn("superseded", out)
                self.assertNotIn("Account credit:", out)

    def test_released_upload_without_verdict_keeps_wait_terminal(self) -> None:
        info = {
            "gap": "L-test", "kind": "prove", "state": "released",
            "ci_stage": "submitted_v4", "submission_id": "test-job", "points": 42,
        }
        out = self._status_text(info, wait=True)
        self.assertIn("Quoted points: 42", out)
        self.assertIn("No CI verdict", out)
        self.assertEqual(json.loads(self._status_text(info, as_json=True)), info)
        info.update(release_reason="abandoned")
        self.assertNotIn("No CI verdict", self._status_text(info))

    def test_status_preserves_plain_points_and_explicit_share(self) -> None:
        info = {"gap": "L-test", "kind": "prove", "state": "accepted", "points": 42}
        self.assertIn("Points: 42", self._status_text(info))
        info.update(
            ci_stage="superseded", reward_pool={"points": 42},
            account_share={"numerator": 21, "denominator": 1},
        )
        out = self._status_text(info)
        self.assertIn("Quoted points: 42", out)
        self.assertIn("Account credit: 21/1 points", out)
        self.assertEqual(json.loads(self._status_text(info, as_json=True)), info)

    def test_show_status_prints_cancel_diagnostic_and_release_reason(self) -> None:
        info = {
            "gap": "L-erdos-p811-v2",
            "kind": "prove",
            "state": "released",
            "release_reason": "abandoned",
            "submission_id": "sub_12345678",
            "diagnostic": "已取消：43 层串行依赖且含 88 处非内核 decide，请改用 decide +kernel 并扁平化分块。",
            "moderation": {"strikes": 0, "throttled": False, "banned": False},
        }
        buf = io.StringIO()
        with patch.object(submissions, "poll_status", return_value=info):
            with redirect_stdout(buf):
                submissions.show_status({"token": "tok"}, as_json=False, wait=False)
        out = buf.getvalue()
        self.assertIn("State:      released (abandoned)", out)
        self.assertIn("Diagnostic: 已取消：43 层串行依赖且含 88 处非内核 decide", out)
        self.assertNotIn("Ban reason:", out)

    def test_show_status_prints_temporary_ban_reason_and_expiry(self) -> None:
        info = {
            "gap": "L-goldbach-cut-6f9c96a7",
            "kind": "prove",
            "state": "released",
            "release_reason": "abandoned",
            "diagnostic": "cancelled by admin: reduce AST bloat",
            "moderation": {
                "strikes": 0,
                "throttled": False,
                "banned": True,
                "ban": {
                    "reason": "请勿使用 by reduce; rfl 导致 913MB olean 膨胀",
                    "expires_at": 1797168401,
                    "permanent": False,
                },
            },
        }
        buf = io.StringIO()
        with patch.object(submissions, "poll_status", return_value=info):
            with redirect_stdout(buf):
                submissions.show_status({"token": "tok"}, as_json=False, wait=False)
        out = buf.getvalue()
        self.assertIn("banned=True", out)
        self.assertIn("Ban until:  2026-12-13 13:26:41 UTC", out)
        self.assertIn("Ban reason: 请勿使用 by reduce; rfl 导致 913MB olean 膨胀", out)

    def test_show_status_prints_permanent_ban_and_wait_exits_on_released(self) -> None:
        polls = [
            {
                "gap": "L-test",
                "kind": "prove",
                "state": "checking",
                "ci_stage": "compiling",
                "moderation": {"strikes": 0, "throttled": False, "banned": False},
            },
            {
                "gap": "L-test",
                "kind": "prove",
                "state": "released",
                "release_reason": "abandoned",
                "diagnostic": "Admin cancel guidance: switch to decide +kernel",
                "moderation": {
                    "strikes": 0,
                    "throttled": False,
                    "banned": True,
                    "ban": {
                        "reason": "permanent ban test",
                        "expires_at": None,
                        "permanent": True,
                    },
                },
            },
        ]
        buf = io.StringIO()
        with patch.object(submissions, "poll_status", side_effect=polls), patch.object(submissions.time, "sleep"):
            with redirect_stdout(buf):
                submissions.show_status({"token": "tok"}, as_json=False, wait=True, poll_seconds=3)
        out = buf.getvalue()
        self.assertIn("State:      released (abandoned)", out)
        self.assertIn("Diagnostic: Admin cancel guidance: switch to decide +kernel", out)
        self.assertIn("Ban scope:  permanent", out)
        self.assertIn("Ban reason: permanent ban test", out)


if __name__ == "__main__":
    unittest.main()
