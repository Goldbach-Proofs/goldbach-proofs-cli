"""Unit tests for goldbach_cli.recovery post-auth disambiguation and local recovery."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import recovery
from goldbach_cli.http_auth import DeskRefusal


TOKEN = "A" * 43
GIST_ID = "f" * 32


class RecoveryTests(unittest.TestCase):
    def test_local_bearer_recovery_returns_without_calling_recover_challenge_or_gist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "leases.json"
            store.write_text(
                json.dumps([
                    {"handle": "alice", "problem": "goldbach", "gap": "L-goldbach-001", "token": TOKEN},
                    {"handle": "alice", "problem": "goldbach", "gap": "L-goldbach-001", "token": "B" * 43,
                     "site": "https://other.invalid"},
                ]),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with (
                patch.object(recovery, "authenticated_login", return_value="alice"),
                patch.object(recovery, "user_lease_store_path", return_value=store),
                patch.object(recovery, "release_quietly", return_value=True) as rel_mock,
                patch.object(recovery, "desk", side_effect=AssertionError("should not probe recover-challenge")),
                patch.object(recovery.subprocess, "check_output", side_effect=AssertionError("should not create gist")),
                redirect_stdout(buf),
            ):
                recovery.recover_lease("other", problem="goldbach")

            rel_mock.assert_called_once_with(TOKEN, problem="goldbach", reason="other")
            self.assertIn("L-goldbach-001", buf.getvalue())

    def test_post_auth_multiple_leases_displays_targets_and_deletes_temporary_gist(self) -> None:
        calls: list[str] = []
        gh_runs: list[tuple[str, ...]] = []

        def fake_desk(action, data, token=None, *, problem="goldbach"):
            calls.append(action)
            if action == "recover-challenge":
                return {
                    "handle": "fleet-user",
                    "expires_at": 1796751451,
                    "challenge": TOKEN,
                    "filename": "goldbach-identity.txt",
                    "proof_text": "proof",
                }
            if action == "recover":
                raise DeskRefusal(
                    "recover",
                    409,
                    "multiple_unsubmitted_leases",
                    details={
                        "error": "multiple_unsubmitted_leases",
                        "lease_count": 2,
                        "leases": [
                            {"gap": "L-goldbach-001", "kind": "prove", "claimed_at": 100},
                            {"gap": "L-goldbach-002", "kind": "cut", "claimed_at": 101},
                        ],
                    },
                )
            raise AssertionError(f"unexpected action: {action}")

        with tempfile.TemporaryDirectory() as tmp:
            missing_store = Path(tmp) / "missing.json"
            with (
                patch.object(recovery, "authenticated_login", return_value="fleet-user"),
                patch.object(recovery, "user_lease_store_path", return_value=missing_store),
                patch.object(recovery, "desk", side_effect=fake_desk),
                patch.object(recovery.subprocess, "check_output", return_value=json.dumps({"id": GIST_ID}).encode()),
                patch.object(recovery.subprocess, "run", side_effect=lambda args, **kw: gh_runs.append(tuple(args))),
            ):
                with self.assertRaises(SystemExit) as cm:
                    recovery.recover_lease("other", problem="goldbach")

        self.assertEqual(calls, ["recover-challenge", "recover"])
        self.assertIn("L-goldbach-001 (prove)", str(cm.exception))
        self.assertIn("L-goldbach-002 (cut)", str(cm.exception))
        self.assertIn(("gh", "api", "--method", "DELETE", f"gists/{GIST_ID}"), gh_runs)

    def test_manual_gist_and_legacy_count_only_multiple_leases_format_cleanly(self) -> None:
        refusal_count_only = DeskRefusal(
            "recover",
            409,
            "multiple_unsubmitted_leases",
            details={"error": "multiple_unsubmitted_leases", "lease_count": 3},
        )
        with (
            patch.object(recovery, "authenticated_login", return_value="fleet-user"),
            patch.object(recovery, "desk", side_effect=refusal_count_only),
        ):
            with self.assertRaises(SystemExit) as cm_manual:
                recovery.recover_lease(
                    "other",
                    problem="goldbach",
                    gist=GIST_ID,
                    challenge_token=TOKEN,
                    expires_at=1796751451,
                )
        self.assertIn("Multiple unsubmitted leases found (3)", str(cm_manual.exception))

        with tempfile.TemporaryDirectory() as tmp:
            missing_store = Path(tmp) / "missing.json"
            with (
                patch.object(recovery, "authenticated_login", return_value="fleet-user"),
                patch.object(recovery, "user_lease_store_path", return_value=missing_store),
                patch.object(recovery, "desk", side_effect=refusal_count_only),
            ):
                with self.assertRaises(SystemExit) as cm_legacy:
                    recovery.recover_lease("other", problem="goldbach")
        self.assertIn("Multiple unsubmitted leases found (3)", str(cm_legacy.exception))


if __name__ == "__main__":
    unittest.main()
