"""Unit tests for goldbach_cli.v3_control and `goldbach_cli.py v3` dispatch."""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from goldbach_cli import entrypoint, submissions, v3_control


class SiteConfigTests(unittest.TestCase):
    def test_cli_uses_main_site_without_an_override(self) -> None:
        env = os.environ.copy()
        env.pop("GOLDBACH_SITE", None)
        site = subprocess.check_output(
            [sys.executable, "-c", "from goldbach_cli.config import SITE; print(SITE)"],
            cwd=Path(__file__).resolve().parents[1], env=env, text=True,
        )
        self.assertEqual(site.strip(), "https://www.goldbach.tech")

    def test_cli_preserves_custom_site_and_removes_trailing_slash(self) -> None:
        env = dict(os.environ, GOLDBACH_SITE="https://staging.goldbach.tech/custom/")
        site = subprocess.check_output(
            [sys.executable, "-c", "from goldbach_cli.config import SITE; print(SITE)"],
            cwd=Path(__file__).resolve().parents[1], env=env, text=True,
        )
        self.assertEqual(site.strip(), "https://staging.goldbach.tech/custom")


class V3ControlTests(unittest.TestCase):
    def test_admin_policy_allows_large_import_chain(self) -> None:
        module = "Conjectures.Goldbach.Large"
        entry = "lean/Conjectures/Goldbach/Large.lean"
        count = 1100
        files = {
            f"{entry[:-5]}/Part{i}.lean": f"import {module}.Part{i+1}\ndef p{i} : Nat := {i}\n".encode()
            for i in range(count - 1)
        }
        files[f"{entry[:-5]}/Part{count-1}.lean"] = b"def last : Nat := 1\n"
        files[entry] = (f"import {module}.Part0\ntheorem {module} : True := trivial\n").encode().ljust(131073, b" ")
        policy = {
            "max_bundle_files": 20479,
            "max_bundle_bytes": 20 * 1024 * 1024,
            "max_file_bytes": 20 * 1024 * 1024,
            "max_bundle_decompressed_bytes": 20 * 1024 * 1024,
        }
        self.assertEqual(
            v3_control.local_preflight(
                files, entry_file=entry, kind="prove", task_imports=[], policy_doc=policy, verified_modules=set(),
            ),
            [],
        )

    def test_collect_submission_files_rejects_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            folder = root / "folder"
            folder.mkdir()
            (folder / "Main.lean").write_bytes(b"import Mathlib\n")
            outside = root / "Outside.lean"
            outside.write_bytes(b"import Mathlib\n")
            link = folder / "Helper.lean"
            link.symlink_to(outside)
            with self.assertRaises(SystemExit) as ctx:
                v3_control.collect_submission_files(folder, "Main.lean")
            self.assertIn(str(link), str(ctx.exception))

    def test_build_client_scopes_saved_token_to_saved_url(self) -> None:
        saved_url = "https://saved.example"
        other_url = "https://other.example"
        buf = io.StringIO()
        with (
            patch("goldbach_cli.v3_control.load_config", return_value={"url": saved_url, "token": "saved"}),
            patch.dict("os.environ", {}, clear=True),
            redirect_stderr(buf),
        ):
            self.assertEqual(v3_control.build_client(argparse.Namespace(url=other_url)).token, "")
            self.assertEqual(v3_control.build_client(argparse.Namespace(url=saved_url + "/")).token, "saved")
            self.assertEqual(v3_control.build_client(argparse.Namespace(url=other_url, token="explicit")).token, "explicit")
        self.assertEqual(len(buf.getvalue().splitlines()), 1)
        self.assertIn(saved_url, buf.getvalue())
        self.assertIn("login", buf.getvalue())
        self.assertIn("--token", buf.getvalue())

    def test_v3_submit_telemetry_and_content_types(self) -> None:
        entry = "lean/Conjectures/Goldbach/Demo.lean"
        source = b"import Mathlib\n"
        flags = ["--reasoning-effort", "unknown", "--token-usage", "0", "--task-time-ms", str(2**63 - 1)]
        cases = (
            ({entry: source}, [], "application/json"),
            ({entry: source}, flags, "application/json"),
            ({entry: source, "Helper.lean": source}, [], "application/gzip"),
            ({entry: source, "Helper.lean": source}, flags, None),
            ({entry: source.ljust(256 * 1024 + 1)}, flags, None),
        )
        for files, extra, content_type in cases:
            with (
                self.subTest(lengths=[len(data) for data in files.values()], extra=extra),
                patch.object(v3_control, "build_client", return_value=v3_control.Client("https://test.example")),
                patch.object(v3_control, "collect_submission_files", return_value=files),
                patch.object(v3_control, "record_local_submission"),
                patch.object(v3_control, "urlopen") as urlopen,
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                response = urlopen.return_value.__enter__.return_value
                response.status = 200
                response.headers = {"Content-Type": "application/json"}
                response.read.return_value = json.dumps({"target_file": entry, "submission_id": "demo"}).encode()
                argv = ["submit", "L-goldbach-demo", "unused", "--skip-preflight"] + extra
                if content_type is None:
                    with self.assertRaisesRegex(SystemExit, "telemetry.*JSON"):
                        v3_control.main(argv)
                    self.assertEqual(urlopen.call_count, 3)
                    continue
                v3_control.main(argv)
                self.assertEqual(urlopen.call_count, 4)
                request = urlopen.call_args.args[0]
                self.assertIn("/api/v1/submissions", request.full_url)
                self.assertEqual(request.get_header("Content-type"), content_type)
                if content_type == "application/json":
                    expected = {
                        "task_id": "L-goldbach-demo", "kind": "prove", "model": "unknown",
                        "harness": "custom-agent", "harness_version": "",
                        "files": [{"path": entry, "content": source.decode()}],
                    }
                    if extra:
                        expected.update(reasoning_effort=None, token_usage=0, task_time_ms=2**63 - 1)
                    self.assertEqual(json.loads(request.data), expected)
                else:
                    self.assertEqual(request.data[:2], b"\x1f\x8b")
                    self.assertNotIn("reasoning_effort", request.full_url)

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

    def test_desk_show_status_displays_ci_stage_and_log(self) -> None:
        buf = io.StringIO()
        sample = {
            "gap": "L-goldbach-demo",
            "kind": "prove",
            "state": "checking",
            "ci_stage": "compiling",
            "ci_log": "[1/2] OK Conjectures.Demo (2j/4t) wall=10.0s peak=6.50GiB\n",
            "ci_log_truncated": True,
        }
        with patch("goldbach_cli.submissions.poll_status", return_value=sample), redirect_stdout(buf):
            submissions.show_status({"token": "tok"}, as_json=False, wait=False)
        text = buf.getvalue()
        self.assertIn("Stage:      compiling", text)
        self.assertIn("CI Log (tail):", text)
        self.assertIn("peak=6.50GiB", text)

    def test_v3_wait_submission_streams_ci_log_deltas(self) -> None:
        fake_client = MagicMock()
        fake_client.request.side_effect = [
            {
                "id": "sub_1",
                "state": "running",
                "job": {"stage": "compiling"},
                "ci_log": "[1/2] OK ModA (4j/4t) peak=2.0GiB\n",
            },
            {
                "id": "sub_1",
                "state": "accepted",
                "job": {"stage": "completed"},
                "ci_log": "[1/2] OK ModA (4j/4t) peak=2.0GiB\n[2/2] OK ModB (2j/4t) peak=8.0GiB\n",
            },
        ]
        buf = io.StringIO()
        with patch("goldbach_cli.v3_control.time.sleep"), redirect_stdout(buf):
            final = v3_control._wait_submission(fake_client, "sub_1", poll_interval=0.01, as_json=False)
        self.assertEqual(final["state"], "accepted")
        out = buf.getvalue()
        self.assertEqual(out.count("OK ModA"), 1)
        self.assertEqual(out.count("OK ModB"), 1)


if __name__ == "__main__":
    unittest.main()
