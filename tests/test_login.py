"""Exercise interrupted GitHub login reads without contacting GitHub or the desk."""

import subprocess
import unittest
from unittest.mock import call, patch

from goldbach_cli import config, submissions


LOGIN = ("gh", "api", "user", "--jq", ".login")
EOF = 'Get "https://api.github.com/user": EOF\n'


def failed(stderr, code=1):
    return subprocess.CalledProcessError(code, LOGIN, stderr=stderr)


class LoginTests(unittest.TestCase):
    def test_success_reads_once(self):
        with patch.object(config, "command", return_value="alice") as command:
            self.assertEqual(config.authenticated_login(), "alice")
        command.assert_called_once_with(*LOGIN)

    def test_retry_only_the_interrupted_read(self):
        for message in (EOF, EOF.replace("EOF", "unexpected EOF").encode()):
            with self.subTest(message=message), patch.object(
                config, "command", side_effect=[failed(message), "alice"]
            ) as command:
                self.assertEqual(config.authenticated_login(), "alice")
                self.assertEqual(command.call_args_list, [call(*LOGIN)] * 2)

    def test_second_failure_is_propagated(self):
        last = failed(EOF)
        with patch.object(config, "command", side_effect=[failed(EOF), last]) as command:
            with self.assertRaises(subprocess.CalledProcessError) as raised:
                config.authenticated_login()
        self.assertIs(raised.exception, last)
        self.assertEqual(command.call_count, 2)

    def test_other_errors_are_propagated_without_retry(self):
        for error in (
            failed("gh: Bad credentials (HTTP 401)"),
            failed("gh: API rate limit exceeded (HTTP 403)"),
            failed("gh: message ending in EOF"),
            failed(EOF, code=4),
            failed(None),
        ):
            with self.subTest(error=error), patch.object(config, "command", side_effect=error) as command:
                with self.assertRaises(subprocess.CalledProcessError) as raised:
                    config.authenticated_login()
                self.assertIs(raised.exception, error)
                command.assert_called_once_with(*LOGIN)

    def test_submit_still_checks_the_returned_login(self):
        state = {"handle": "alice", "branch": "test"}
        with (
            patch.object(submissions, "current_branch", return_value="test"),
            patch.object(config, "command", side_effect=[failed(EOF), "bob"]),
            patch.object(submissions, "read_submission_sources") as collect,
            self.assertRaisesRegex(SystemExit, "same GitHub account"),
        ):
            submissions.submit_private(None, state, None)
        collect.assert_not_called()
