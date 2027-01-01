"""Exercise both direct submission entry points with an offline Desk."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import archive_submit, entrypoint, submissions
from goldbach_cli.config import save
from goldbach_cli.http_auth import DeskRefusal


class DirectSubmissionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "receipt.json"
        self.original = {
            "base": "base", "handle": "alice", "branch": "task", "kind": "prove", "direct": True,
            "gap": {"id": "L-demo", "file": "demo.lean", "module": "Demo", "statement": "True"},
            "token": "a" * 43, "submitted_head": "head", "agent": {}, "compile_profile": "auto",
            "requested": {"pr": 0, "submission_id": "old", "head": "head", "uploaded": True},
        }
        save(self.path, self.original)

    def read(self):
        return json.loads(self.path.read_bytes())

    def submit(self, reply, **options):
        with (
            patch.object(submissions, "current_branch", return_value="task"),
            patch.object(submissions, "authenticated_login", return_value="alice"),
            patch.object(submissions, "command", side_effect=["", "head", str(self.root)]),
            patch.object(submissions, "read_submission_sources", return_value={"demo.lean": b"example"}),
            patch.object(submissions, "ensure_contributor_pass", return_value="test-pass"),
            patch.object(submissions, "desk", side_effect=reply),
            patch.object(submissions, "upload_private_bundle", side_effect=SystemExit("upload failed")),
            redirect_stdout(io.StringIO()),
        ):
            submissions.submit_private(self.path, self.read(), {}, **options)

    def test_failed_replacement_preserves_status_and_reuses_key_after_restart(self):
        for options in ({"replace": True}, {"compile_profile": "2j1t"}, {}):
            with self.subTest(options=options):
                self.original["requested"]["uploaded"] = bool(options)
                save(self.path, self.original)
                replies = [DeskRefusal("submit-direct", 504, "offline")]
                if not options:
                    replies.insert(0, DeskRefusal("submit-direct", 409, "submission_key_conflict"))
                with self.assertRaises(DeskRefusal) as failure:
                    self.submit(replies, **options)
                self.assertEqual(failure.exception.status, 504)
                state = self.read()
                pending = state.pop("pending_direct")
                self.assertEqual(state, self.original)
                self.assertNotEqual(pending["token"], state["token"])
                with patch.object(submissions, "desk", return_value={}) as status:
                    submissions.poll_status(self.read())
                self.assertEqual(status.call_args.args[2], self.original["token"])

                def recover(action, body, token, expected=pending["token"], **kwargs):
                    self.assertEqual(token, expected)
                    return {"submission_id": "new", "already_received": True}

                self.submit(recover, **options)
                confirmed = self.read()
                self.assertEqual(confirmed["token"], pending["token"])
                self.assertEqual(confirmed["requested"]["submission_id"], "new")
                self.assertTrue(confirmed["requested"]["uploaded"])
                self.assertNotIn("pending_direct", confirmed)

    def test_invalid_receipt_and_changed_request_do_not_overwrite_confirmed_state(self):
        for receipt in ({"already_received": True}, {"submission_id": "new", "upload_url": "missing-ticket"}):
            with self.assertRaisesRegex(SystemExit, "invalid submit-direct receipt"):
                self.submit([receipt], replace=True)
            self.assertEqual(self.read()["token"], self.original["token"])
        pending = self.read()["pending_direct"]
        with self.assertRaisesRegex(SystemExit, "timeout"):
            self.submit([SystemExit("timeout")], compile_profile="2j1t")
        self.assertNotEqual(self.read()["pending_direct"]["token"], pending["token"])
        with (
            patch.object(submissions, "ensure_contributor_pass", return_value="test-pass"),
            patch.object(submissions, "desk", return_value={}) as cancel,
            redirect_stdout(io.StringIO()),
        ):
            submissions.cancel_submission(self.path, self.read())
        self.assertEqual(cancel.call_args.args[2], self.original["token"])
        self.assertNotIn("pending_direct", self.read())

    def test_upload_failure_keeps_new_registered_receipt(self):
        receipt = {"submission_id": "new", "upload_url": "https://example.invalid", "upload_ticket": "ticket"}
        with self.assertRaisesRegex(SystemExit, "upload failed"):
            self.submit([receipt], replace=True)
        state = self.read()
        self.assertNotEqual(state["token"], self.original["token"])
        self.assertEqual(state["requested"]["submission_id"], "new")
        self.assertFalse(state["requested"]["uploaded"])
        self.assertNotIn("pending_direct", state)

    def test_submit_gap_preserves_archive_receipt_until_registration_succeeds(self):
        suffix = "43eedbd602c52072bc2f63c4"
        module = "Conjectures.Cuts.Task" + suffix
        entry = "lean/Conjectures/Cuts/Task" + suffix + ".lean"
        gap = {"id": "L-goldbach-cut-" + suffix, "module": module, "file": entry, "statement": "True"}
        source = self.root / entry
        source.parent.mkdir(parents=True)
        source.write_text(f"import Mathlib\ntheorem {module} : True := trivial\n", encoding="utf-8", newline="\n")
        self.path = archive_submit._state_file_for(self.root, gap["id"])

        def invoke(*flags):
            argv = ["goldbach_cli.py", "submit-gap", str(self.root), "--model", "demo",
                    "--token-usage", "unknown", "--task-time-ms", "123", *flags]
            with patch("sys.argv", argv), redirect_stdout(io.StringIO()):
                entrypoint.main()

        def desk(action, body, token=None, **kwargs):
            if action == "prepare-task":
                return {"gap": gap}
            if action == "status":
                self.assertEqual(token, original["token"])
                return {}
            self.assertEqual(action, "submit-direct")
            keys.append(token)
            reply = replies.pop(0)
            if isinstance(reply, DeskRefusal):
                raise reply
            return {"submission_id": reply, "already_received": True}

        with (
            patch.object(archive_submit, "_resolve_handle", return_value="alice"),
            patch.object(archive_submit, "ensure_contributor_pass", return_value="test-pass"),
            patch.object(archive_submit, "desk", side_effect=desk),
            patch("urllib.request.build_opener", side_effect=AssertionError("unexpected upload")),
        ):
            for flags in (["--replace"], ["--compile-profile", "2j1t"], []):
                with self.subTest(flags=flags):
                    self.path.unlink(missing_ok=True)
                    keys = []
                    replies = ["old", DeskRefusal("submit-direct", 504, "offline"), "new"]
                    if not flags:
                        replies.insert(1, DeskRefusal("submit-direct", 409, "submission_key_conflict"))
                    invoke()
                    original = self.read()
                    with self.assertRaises(DeskRefusal):
                        invoke(*flags)
                    failed = self.read()
                    self.assertEqual(failed.pop("pending_direct")["token"], keys[-1])
                    self.assertEqual(failed, original)
                    self.assertNotEqual(keys[-1], original["token"])
                    invoke("--status")
                    invoke(*flags)
                    self.assertEqual(keys[-1], keys[-2])
                    self.assertEqual(self.read()["submission_id"], "new")
                    self.assertEqual(self.read()["token"], keys[-1])
                    self.assertNotIn("pending_direct", self.read())
