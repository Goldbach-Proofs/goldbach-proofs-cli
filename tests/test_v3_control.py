"""Unit tests for goldbach_cli.v3_control and `goldbach_cli.py v3` dispatch."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from goldbach_cli import entrypoint, v3_control


class V3ControlTests(unittest.TestCase):
    def test_v3_dispatch_task_add_from_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tasks_file = Path(tmp) / "tasks.json"
            tasks_file.write_text(
                json.dumps(
                    {
                        "desk": "goldbach",
                        "tasks": [
                            {
                                "id": "L-goldbach-demo",
                                "statement": "1 + 1 = 2",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            fake_client = MagicMock()
            fake_client.request.return_value = {"status": "published", "tasks": [{"id": "L-goldbach-demo"}]}
            buf = io.StringIO()
            with (
                patch("goldbach_cli.v3_control.build_client", return_value=fake_client),
                patch(
                    "sys.argv",
                    ["goldbach_cli.py", "v3", "task", "add", "--file", str(tasks_file), "--dry-run"],
                ),
                redirect_stdout(buf),
            ):
                entrypoint.main()

            fake_client.request.assert_called_once_with(
                "POST",
                "/api/v1/tasks",
                params={"skip_lean_check": "", "dry_run": "1"},
                json_body={"desk": "goldbach", "tasks": [{"id": "L-goldbach-demo", "statement": "1 + 1 = 2"}]},
            )
            out = json.loads(buf.getvalue())
            self.assertEqual(out["status"], "published")

    def test_v3_task_move_visibility_delete_and_route_delete(self) -> None:
        fake_client = MagicMock()
        fake_client.request.return_value = {"ok": True}
        with patch("goldbach_cli.v3_control.build_client", return_value=fake_client):
            with redirect_stdout(io.StringIO()):
                v3_control.main(["task", "move", "L-goldbach-x", "--desk", "twin-primes", "--route", "r1", "--reason", "reorg"])
            fake_client.request.assert_called_with(
                "POST",
                "/api/v1/tasks/L-goldbach-x/move",
                json_body={"reason": "reorg", "desk": "twin-primes", "route_id": "r1"},
            )

            with redirect_stdout(io.StringIO()):
                v3_control.main(["task", "visibility", "L-goldbach-x", "--visibility", "hidden", "--reason", "draft"])
            fake_client.request.assert_called_with(
                "POST",
                "/api/v1/tasks/L-goldbach-x/visibility",
                json_body={"visibility": "hidden", "reason": "draft"},
            )

            with redirect_stdout(io.StringIO()):
                v3_control.main(["task", "delete", "L-goldbach-x", "--reason", "dup"])
            fake_client.request.assert_called_with(
                "POST",
                "/api/v1/tasks/L-goldbach-x/delete",
                json_body={"reason": "dup"},
            )

            with redirect_stdout(io.StringIO()):
                v3_control.main(["route", "delete", "--desk", "goldbach", "--id", "old-route", "--reason", "obsolete"])
            fake_client.request.assert_called_with(
                "POST",
                "/api/v1/routes/goldbach/old-route/delete",
                json_body={"reason": "obsolete"},
            )

    def test_local_preflight_allows_multi_file_refute_and_rejects_cut(self) -> None:
        entry = "lean/Conjectures/Cuts/Refute0123456789abcdef01234567.lean"
        helper = "lean/Conjectures/Cuts/Refute0123456789abcdef01234567/Witness.lean"
        files = {
            entry: (
                b"import Mathlib\n"
                b"import Conjectures.Cuts.Refute0123456789abcdef01234567.Witness\n"
                b"theorem Conjectures.Cuts.Refute0123456789abcdef01234567 : Not False := w\n"
            ),
            helper: b"import Mathlib\nlemma w : Not False := fun h => h\n",
        }
        pol = {"max_file_bytes": 128 * 1024, "max_bundle_bytes": 8 * 1024 * 1024, "max_bundle_files": 64}
        self.assertEqual(
            v3_control.local_preflight(
                files,
                entry_file=entry,
                kind="refute",
                task_imports=[],
                policy_doc=pol,
                verified_modules=set(),
            ),
            [],
        )
        cut_errs = v3_control.local_preflight(
            files,
            entry_file=entry,
            kind="cut",
            task_imports=[],
            policy_doc=pol,
            verified_modules=set(),
        )
        self.assertTrue(any("single file" in e for e in cut_errs), cut_errs)


if __name__ == "__main__":
    unittest.main()
