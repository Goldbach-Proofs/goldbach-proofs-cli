"""Unit tests for goldbach_cli.v3 parser and command handlers."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from goldbach_cli.core.transport import ApiError
from goldbach_cli import parser


class FakeClient:
    def __init__(self, responses: dict[tuple[str, str], object] | None = None):
        self.responses = responses or {}
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method: str, path: str, **kwargs):
        self.calls.append((method, path, kwargs))
        val = self.responses.get((method, path))
        if isinstance(val, Exception):
            raise val
        return val


class CliTests(unittest.TestCase):
    def test_tasks_json_flag_before_and_after_subcommand(self) -> None:
        fake = FakeClient(
            {
                ("GET", "/api/v1/tasks"): {
                    "tasks": [{"id": "L-1", "desk": "goldbach", "points": 10, "readiness": "ready"}],
                    "total": 1,
                }
            }
        )
        for argv in (["--json", "tasks"], ["tasks", "--json"]):
            buf = io.StringIO()
            with patch("goldbach_cli.commands.build_client", return_value=fake), redirect_stdout(buf):
                parser.main(argv)
            data = json.loads(buf.getvalue())
            self.assertEqual(data["total"], 1)

    def test_login_with_token_and_config_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeClient({("GET", "/api/v1/whoami"): {"handle": "alice", "scopes": ["submit"]}})
            buf = io.StringIO()
            env = {**os.environ, "XDG_CONFIG_HOME": tmp}
            with (
                patch.dict(os.environ, env, clear=True),
                patch("goldbach_cli.commands.Client", return_value=fake),
                redirect_stdout(buf),
            ):
                parser.main(["login", "--token", "tok123", "--json"])
            out = json.loads(buf.getvalue())
            self.assertTrue(out["ok"])
            self.assertEqual(out["handle"], "alice")
            cfg_file = Path(tmp) / "goldbach-v3" / "config.json"
            self.assertTrue(cfg_file.is_file())
            self.assertEqual(json.loads(cfg_file.read_text(encoding="utf-8"))["token"], "tok123")

    def test_api_error_emits_structured_json_when_requested(self) -> None:
        fake = FakeClient({("GET", "/api/v1/whoami"): ApiError(401, "unauthorized", "bad token")})
        err_buf = io.StringIO()
        with patch("goldbach_cli.commands.build_client", return_value=fake), redirect_stderr(err_buf):
            with self.assertRaises(SystemExit) as ctx:
                parser.main(["--json", "whoami"])
        self.assertEqual(ctx.exception.code, 1)
        payload = json.loads(err_buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "unauthorized")

    def test_submit_directory_uses_gzip_gbdl_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            (work / "Task123").mkdir(parents=True)
            (work / "Task123.lean").write_text(
                "import Mathlib\nimport Conjectures.Cuts.Task123.Helper\n"
                "theorem Conjectures.Cuts.Task123 : True := trivial\n",
                encoding="utf-8",
            )
            (work / "Task123" / "Helper.lean").write_text("def h := 1\n", encoding="utf-8")

            fake = FakeClient(
                {
                    ("POST", "/api/v1/prepare"): {
                        "target_file": "lean/Conjectures/Cuts/Task123.lean",
                        "target_module": "Conjectures.Cuts.Task123",
                        "task": {"imports": []},
                    },
                    ("GET", "/api/v1/policy"): {"forbidden_patterns": [r"\bsorry\b"]},
                    ("GET", "/verified-imports.json"): {},
                    ("POST", "/api/v1/submissions"): {
                        "submission_id": "sub_1",
                        "file_count": 2,
                        "total_bytes": 120,
                    },
                }
            )
            buf = io.StringIO()
            env = {**os.environ, "XDG_STATE_HOME": tmp}
            with (
                patch.dict(os.environ, env, clear=True),
                patch("goldbach_cli.commands.build_client", return_value=fake),
                redirect_stdout(buf),
            ):
                parser.main(["submit", "L-goldbach-cut-123", str(work)])

            sub_calls = [c for c in fake.calls if c[0] == "POST" and c[1] == "/api/v1/submissions"]
            self.assertEqual(len(sub_calls), 1)
            self.assertEqual(sub_calls[0][2]["content_type"], "application/gzip")
            self.assertIsNotNone(sub_calls[0][2]["raw_body"])

    def test_report_switch_and_renew_heartbeat_commands(self) -> None:
        fake = FakeClient(
            {
                ("POST", "/api/v1/heartbeats"): {
                    "lease_id": 7,
                    "task_id": "L-goldbach-1",
                    "desk": "goldbach",
                    "expires_at": 1000180,
                    "elapsed_seconds": 0,
                    "credited_hours": 0,
                    "credited_now": 0,
                    "heartbeat_bonus_points": 0,
                    "next_bonus_at": 1003600,
                },
                ("POST", "/api/v1/heartbeats/7/renew"): {
                    "lease_id": 7,
                    "task_id": "L-goldbach-1",
                    "desk": "goldbach",
                    "expires_at": 1003780,
                    "elapsed_seconds": 3600,
                    "credited_hours": 1,
                    "credited_now": 1,
                    "heartbeat_bonus_points": 1,
                    "next_bonus_at": 1007200,
                },
            }
        )
        buf = io.StringIO()
        with patch("goldbach_cli.commands.build_client", return_value=fake), redirect_stdout(buf):
            parser.main(["report", "L-goldbach-1", "--json"])
        out = json.loads(buf.getvalue())
        self.assertEqual(out["lease_id"], 7)
        self.assertEqual(fake.calls[-1], ("POST", "/api/v1/heartbeats", {"json_body": {"task_id": "L-goldbach-1"}}))

        buf = io.StringIO()
        with patch("goldbach_cli.commands.build_client", return_value=fake), redirect_stdout(buf):
            parser.main(["renew-report", "7", "--json"])
        renewed = json.loads(buf.getvalue())
        self.assertEqual(renewed["credited_now"], 1)
        self.assertEqual(fake.calls[-1], ("POST", "/api/v1/heartbeats/7/renew", {"json_body": {}}))

        buf = io.StringIO()
        with patch("goldbach_cli.commands.build_client", return_value=fake), redirect_stdout(buf):
            parser.main(["report", "L-goldbach-2", "--replace", "7", "--json"])
        self.assertEqual(
            fake.calls[-1],
            ("POST", "/api/v1/heartbeats", {"json_body": {"task_id": "L-goldbach-2", "replace_lease_id": 7}}),
        )


if __name__ == "__main__":
    unittest.main()
