import unittest
from http.client import IncompleteRead
from unittest.mock import patch
from goldbach_cli import project


class ProjectCommands(unittest.TestCase):
    @patch.object(project, "Client")
    def test_public(self, client):
        client.return_value.request.return_value = {"project": "sample"}
        project.main(["show", "sample"])
        client.assert_called_once_with(project.SITE)

    @patch.object(project, "Client")
    @patch.object(project, "load_latest_cached_contributor_pass", return_value="test")
    @patch.object(project, "authenticated_login", return_value="Alice")
    def test_identity(self, login, cached, client):
        client.return_value.request.return_value = {"project": "sample"}
        project.main(["claim", "sample", "T000001"])
        cached.assert_called_once_with(handle="Alice", site=project.SITE)
        self.assertEqual(client.return_value.request.call_args.kwargs["json_body"], {"task":"T000001"})
        self.assertEqual(client.return_value.request.call_args.args, ("POST", "/api/v1/projects/sample/claim"))
        project.main(["submit", "sample", "123"])
        self.assertEqual(client.return_value.request.call_args.kwargs["json_body"], {"pr":123})
        self.assertEqual(client.return_value.request.call_args.args, ("POST", "/api/v1/projects/sample/submit"))

    @patch.object(project, "Client")
    @patch.object(project, "load_latest_cached_contributor_pass", return_value="test")
    @patch.object(project, "authenticated_login", return_value="Alice")
    def test_unconfirmed_write_directs_to_read_only_check(self, login, cached, client):
        request = client.return_value.request
        for reply in (
            IncompleteRead(b"partial text", 12),
            TimeoutError("private detail"),
            project.ApiError(0, "connection_error", "private detail"),
            project.ApiError(502, "bad_gateway", "private detail"),
            project.ApiError(200, "invalid_response", "private detail"),
            {"project": "other"},
        ):
            with self.subTest(reply=reply):
                request.reset_mock()
                request.side_effect = [reply]
                with self.assertRaises(SystemExit) as failure:
                    project.main(["submit", "sample", "123"])
                request.assert_called_once()
                self.assertEqual(request.call_args.args, ("POST", "/api/v1/projects/sample/submit"))
                message = str(failure.exception)
                self.assertIn("unknown", message)
                self.assertIn("project show sample", message)
                self.assertNotIn("private detail", message)
                self.assertNotIn("partial text", message)

    @patch.object(project, "Client")
    @patch.object(project, "load_latest_cached_contributor_pass", return_value="test")
    @patch.object(project, "authenticated_login", return_value="Alice")
    def test_project_rejection_stays_definitive(self, login, cached, client):
        client.return_value.request.side_effect = project.ApiError(409, "already_claimed", "private detail")
        with self.assertRaises(SystemExit) as failure:
            project.main(["claim", "sample", "T000001"])
        self.assertEqual(str(failure.exception), "Project request failed (already_claimed)")

    @patch.object(project, "Client")
    def test_truncated_read_does_not_suggest_an_unconfirmed_write(self, client):
        client.return_value.request.side_effect = IncompleteRead(b"partial text", 12)
        with self.assertRaises(SystemExit) as failure:
            project.main(["show", "sample"])
        self.assertIn("IncompleteRead", str(failure.exception))
        self.assertNotIn("unknown", str(failure.exception))

    def test_no_role_override_or_path(self):
        for args in [["join", "../other"], ["join", "sample", "reviewer"], ["claim", "sample"],
                     ["submit", "sample", "-1"], ["submit", "sample", "42/merge"]]:
            with self.assertRaises(SystemExit):
                project.main(args)
