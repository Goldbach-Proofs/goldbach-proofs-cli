"""Offline checks for Desk replies that arrive with a successful HTTP status."""

import gzip
import http.client
import io
import sys
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from goldbach_cli import entrypoint, http_auth, submissions


def response(data, **headers):
    reply = io.BytesIO(data)
    reply.status = 200
    reply.headers = headers
    return reply


class DeskResponseTests(unittest.TestCase):
    def test_prepare_explains_html_without_printing_the_page(self):
        page = b"<!doctype html><title>page-specific detail</title>"
        out = io.StringIO()
        with (
            patch("urllib.request.build_opener") as build,
            patch.object(sys, "argv", ["goldbach_cli.py", "prepare", "L-goldbach-demo"]),
            redirect_stdout(out),
        ):
            build.return_value.open.return_value = response(
                page, **{"Content-Type": "text/html; charset=utf-8"}
            )
            with self.assertRaises(SystemExit) as caught:
                entrypoint.run()
        message = str(caught.exception)
        for expected in ("prepare-task", "HTTP 200", "HTML", "JSON", "GOLDBACH_SITE", "https://www.goldbach.tech"):
            self.assertIn(expected, message)
        self.assertNotIn("page-specific detail", message)
        self.assertEqual(out.getvalue(), "")
        build.return_value.open.assert_called_once()

    def test_unusable_replies_do_not_replay_a_write(self):
        cases = [
            (b"  ", {}, "empty"),
            (b'{"partial":', {}, "JSON"),
            (b"\xff", {}, "JSON"),
            (b"[" * 2000 + b"]" * 2000, {}, "JSON"),
            (b"null", {}, "JSON"),
            (b"[]", {}, "JSON"),
            (gzip.compress(b"  <HTML>maintenance</HTML>"), {"Content-Encoding": "gzip"}, "HTML"),
            (gzip.compress(b"{}")[:-4], {"Content-Encoding": "gzip"}, "unreadable gzip"),
        ]
        for data, headers, expected in cases:
            with self.subTest(expected=expected, data=data[:12]), patch("urllib.request.build_opener") as build:
                build.return_value.open.return_value = response(data, **headers)
                with self.assertRaisesRegex(SystemExit, expected):
                    http_auth.desk("display-register", {"gap": "L-goldbach-demo"})
                build.return_value.open.assert_called_once()

    def test_short_read_never_exposes_partial_data_or_resends_the_request(self):
        with patch("urllib.request.build_opener") as build:
            reply = build.return_value.open.return_value.__enter__.return_value
            reply.status = 200
            reply.read.side_effect = http.client.IncompleteRead(b"private details", 5)
            with self.assertRaisesRegex(SystemExit, "incomplete response") as caught:
                http_auth.desk("submit-direct", {})
            self.assertIn("Check submission status", str(caught.exception))
            self.assertNotIn("private details", str(caught.exception))
            build.return_value.open.assert_called_once()

    def test_ambiguous_submission_prompts_a_status_check(self):
        for action in ("submit", "submit-direct"):
            with self.subTest(action=action), patch("urllib.request.build_opener") as build:
                build.return_value.open.return_value = response(b"<html>maintenance</html>")
                with self.assertRaisesRegex(SystemExit, "Check submission status") as caught:
                    http_auth.desk(action, {})
                self.assertNotIsInstance(caught.exception, http_auth.DeskRefusal)
                build.return_value.open.assert_called_once()

    def test_valid_object_survives_a_missing_or_incorrect_media_type(self):
        for headers in ({}, {"Content-Type": "text/html"}, {"Content-Encoding": "gzip"}):
            with self.subTest(headers=headers), patch("urllib.request.build_opener") as build:
                build.return_value.open.return_value = response(b'{"state":"queued"}', **headers)
                self.assertEqual(http_auth.desk("status", {}), {"state": "queued"})

    def test_status_poll_can_recover_after_a_temporary_html_page(self):
        with (
            patch("urllib.request.build_opener") as build,
            patch.object(submissions.time, "sleep") as sleep,
            redirect_stderr(io.StringIO()) as err,
        ):
            build.return_value.open.side_effect = [
                response(b"<html>temporary page</html>"),
                response(b'{"state":"queued"}'),
            ]
            result = submissions.poll_status({"token": None}, attempts=2, delay=1)
        self.assertEqual(result, {"state": "queued"})
        sleep.assert_called_once_with(1)
        self.assertIn("HTML", err.getvalue())

    def test_display_retry_after_is_still_honored(self):
        with patch("urllib.request.build_opener") as build, patch.object(http_auth.time, "sleep") as sleep:
            build.return_value.open.side_effect = [
                urllib.error.HTTPError("https://example.invalid/", 429, "Busy", {"Retry-After": "7"}, io.BytesIO()),
                response(b'{"ok":true}'),
            ]
            self.assertEqual(http_auth.desk("display-register", {}), {"ok": True})
            sleep.assert_called_once_with(7)
            self.assertEqual(build.return_value.open.call_count, 2)

    def test_refusal_hints_hide_request_credentials_and_close_the_body(self):
        raw = b'{"error":"no_access","message":"demo-pass demo-lease demo-secret demo-stage"}'
        refused = urllib.error.HTTPError(
            "https://example.invalid/", 403, "Forbidden", {"Content-Encoding": "gzip"}, io.BytesIO(gzip.compress(raw))
        )
        with patch("urllib.request.build_opener") as build, patch.object(
            http_auth, "staging_auth_header", return_value="demo-stage"
        ):
            build.return_value.open.side_effect = refused
            with self.assertRaises(http_auth.DeskRefusal) as caught:
                http_auth.desk("claim", {"token": "demo-lease"}, token="demo-secret", auth_pass="demo-pass")
        self.assertTrue(refused.closed)
        self.assertNotIn("demo-", str(caught.exception))
        self.assertEqual(str(caught.exception).count("[hidden]"), 4)

    def test_real_refusal_keeps_its_status_and_reason(self):
        with patch("urllib.request.build_opener") as build:
            build.return_value.open.side_effect = urllib.error.HTTPError(
                "https://example.invalid/", 409, "Conflict", {},
                io.BytesIO(b'{"error":"task_closed","gap_status":"cut_inactive"}'),
            )
            with self.assertRaises(http_auth.DeskRefusal) as caught:
                http_auth.desk("prepare-task", {})
        self.assertEqual((caught.exception.status, caught.exception.reason), (409, "task_closed"))
        self.assertEqual(caught.exception.details["gap_status"], "cut_inactive")
