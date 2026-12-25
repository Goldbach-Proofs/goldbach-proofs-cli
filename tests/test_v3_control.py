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
            try:
                link.symlink_to(outside)
            except OSError as exc:
                if getattr(exc, "winerror", None) != 1314:
                    raise
                self.skipTest("Windows account lacks permission to create a symlink")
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
                response.read.return_value = json.dumps({
                    "target_file": entry, "target_module": "Conjectures.Goldbach.Demo",
                    "task": {"id": "L-goldbach-demo", "statement": "True"}, "submission_id": "demo",
                }).encode()
                argv = ["submit", "L-goldbach-demo", "unused", "--skip-preflight"] + extra
                if content_type is None:
                    with self.assertRaisesRegex(SystemExit, "telemetry.*JSON"):
                        v3_control.main(argv)
                    self.assertEqual(urlopen.call_count, 1)
                    continue
                v3_control.main(argv)
                self.assertEqual(urlopen.call_count, 2)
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
            fake_client.request.return_value = {"dry_run": True, "ok": True, "validated": 1}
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
            self.assertTrue(out["dry_run"])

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
                v3_control.main(["task", "visibility", "L-goldbach-x", "--visibility", "reserve", "--reason", "draft"])
            fake_client.request.assert_called_with(
                "POST",
                "/api/v1/tasks/L-goldbach-x/visibility",
                json_body={"visibility": "reserve", "reason": "draft"},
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

    def test_v3_tasks_auto_enables_summary_when_limit_gt_50(self) -> None:
        fake_client = MagicMock()
        fake_client.request.return_value = {
            "total": 1,
            "limit": 100,
            "offset": 0,
            "tasks": [{"id": "L-goldbach-demo", "desk": "goldbach", "points": 10, "readiness": "ready"}],
        }
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with (
            patch.object(v3_control, "build_client", return_value=fake_client),
            redirect_stdout(out_buf),
            redirect_stderr(err_buf),
        ):
            v3_control.main(["tasks", "--desk", "goldbach", "--limit", "100"])
        self.assertIn("summary", fake_client.request.call_args.kwargs["params"])
        self.assertEqual(fake_client.request.call_args.kwargs["params"]["summary"], "1")
        self.assertIn("automatically enables --summary", err_buf.getvalue())
        self.assertIn("L-goldbach-demo", out_buf.getvalue())

    def test_fetch_verified_imports_uses_etag_and_reuses_cache_on_304(self) -> None:
        import gzip as _gzip
        from urllib.error import HTTPError as _HTTPError

        sample = {"Conjectures.Demo": "a" * 64}
        gz = _gzip.compress(json.dumps(sample).encode("utf-8"))

        resp_200 = MagicMock()
        resp_200.__enter__.return_value.status = 200
        resp_200.__enter__.return_value.headers = {"Content-Encoding": "gzip", "ETag": '"ETAG_V1"'}
        resp_200.__enter__.return_value.read.return_value = gz

        err_304 = _HTTPError(
            "https://test.example/verified-imports.json",
            304,
            "Not Modified",
            {"ETag": '"ETAG_V1"'},
            io.BytesIO(b""),
        )

        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td)
            client = v3_control.Client("https://test.example", token="gb_tok")
            with patch.object(v3_control, "urlopen", side_effect=[resp_200, err_304]) as mock_open:
                first = client.fetch_verified_imports(cache_dir=cdir)
                second = client.fetch_verified_imports(cache_dir=cdir)
            self.assertEqual(first, sample)
            self.assertEqual(second, sample)
            self.assertEqual(mock_open.call_count, 2)
            req2 = mock_open.call_args_list[1].args[0]
            self.assertEqual(req2.get_header("If-none-match"), '"ETAG_V1"')
            self.assertEqual(req2.get_header("Accept-encoding"), "gzip")

    def test_catalogue_list_tasks_migrates_to_authenticated_v1_tasks(self) -> None:
        from goldbach_cli import catalogue

        no_tok = v3_control.Client("https://test.example", token="")
        with patch.object(v3_control, "build_client", return_value=no_tok):
            with self.assertRaisesRegex(ValueError, "/api/v1/tasks"):
                catalogue.list_tasks("goldbach", 10)

        fake_client = MagicMock()
        fake_client.token = "gb_valid"
        fake_client.request.return_value = {
            "total": 1,
            "limit": 100,
            "offset": 0,
            "tasks": [{"id": "L-goldbach-1", "desk": "goldbach", "points": 5, "readiness": "ready"}],
        }
        with patch.object(v3_control, "build_client", return_value=fake_client):
            res = catalogue.list_tasks("goldbach", 100, compact=True, include_challenges=True)
        self.assertEqual(res["problem"], "goldbach")
        self.assertEqual(res["available"], 1)
        self.assertEqual(res["tasks"][0]["id"], "L-goldbach-1")
        call_kwargs = fake_client.request.call_args.kwargs
        self.assertEqual(call_kwargs["params"]["summary"], "1")
        self.assertEqual(call_kwargs["params"]["desk"], "goldbach")

    def test_verify_desk_live_probes_v1_tasks_summary_with_auth(self) -> None:
        from goldbach_cli import desks

        fake_client = MagicMock()
        fake_client.base_url = "https://www.goldbach.tech"
        fake_client.token = "gb_valid"
        fake_client.unix_socket = ""
        fake_client.request.return_value = {
            "slug": "erdos",
            "visibility": "public",
            "title_zh": "埃尔德什",
            "title_en": "Erdos",
            "routes": [],
        }
        probed_paths: list[str] = []

        def fake_probe(client, path, **kwargs):
            probed_paths.append(path)
            if "api/" in path:
                return 200, "application/json", b'{"tasks":[]}'
            return 200, "text/html", "<html>site.css 埃尔德什 Erdos</html>".encode("utf-8")

        with patch.object(desks, "_http_probe", side_effect=fake_probe):
            res = desks.verify_desk_live(fake_client, "erdos")
        self.assertTrue(res["ok"])
        self.assertIn("/api/v1/tasks?desk=erdos&limit=5&summary=1", probed_paths)
        self.assertFalse(any(p.endswith("/api/tasks") or "/api/tasks?" in p for p in probed_paths))

    def test_build_client_auto_falls_back_to_cached_contributor_pass(self) -> None:
        cached = "u1.42.alice.9999999999." + "a" * 64
        with (
            patch("goldbach_cli.v3_control.load_config", return_value={}),
            patch("goldbach_cli.v3_control.load_latest_cached_contributor_pass", return_value=cached),
            patch.dict("os.environ", {}, clear=True),
        ):
            # Official URL gets cached contributor pass when no Bearer token is set
            c_default = v3_control.build_client(argparse.Namespace())
            self.assertEqual(c_default.token, "")
            self.assertEqual(c_default.contributor_pass, cached)

            # Mirror URL (movan.tech/goldbach) also gets cached contributor pass
            c_mirror = v3_control.build_client(argparse.Namespace(url="https://www.movan.tech/goldbach"))
            self.assertEqual(c_mirror.contributor_pass, cached)

            # Arbitrary third-party URL does NOT receive cached contributor pass
            c_other = v3_control.build_client(argparse.Namespace(url="https://other.example"))
            self.assertEqual(c_other.contributor_pass, "")

            # Explicit --contributor-pass works for any URL
            c_exp = v3_control.build_client(argparse.Namespace(url="https://other.example", contributor_pass="u1.7.bob.999." + "b" * 64))
            self.assertTrue(c_exp.contributor_pass.startswith("u1.7.bob."))

            # Explicit Bearer token takes precedence over cached contributor pass
            c_tok = v3_control.build_client(argparse.Namespace(token="gb_tok_123"))
            self.assertEqual(c_tok.token, "gb_tok_123")
            self.assertEqual(c_tok.contributor_pass, "")

    def test_catalogue_list_tasks_and_http_probe_work_with_contributor_pass_only(self) -> None:
        from goldbach_cli import catalogue, desks

        cpass = "u1.42.alice.9999999999." + "c" * 64
        client = v3_control.Client("https://test.example", token="", contributor_pass=cpass)
        fake_resp = MagicMock()
        fake_resp.__enter__.return_value.status = 200
        fake_resp.__enter__.return_value.headers = {"Content-Type": "application/json"}
        fake_resp.__enter__.return_value.read.return_value = json.dumps({
            "total": 1,
            "limit": 100,
            "offset": 0,
            "tasks": [{"id": "L-goldbach-pass-1", "desk": "goldbach", "points": 5, "readiness": "ready"}],
        }).encode("utf-8")

        with (
            patch.object(v3_control, "build_client", return_value=client),
            patch.object(v3_control, "urlopen", return_value=fake_resp) as mock_open,
        ):
            res = catalogue.list_tasks("goldbach", 100, compact=True, include_challenges=True)
        self.assertEqual(res["tasks"][0]["id"], "L-goldbach-pass-1")
        req = mock_open.call_args.args[0]
        self.assertEqual(req.get_header("X-goldbach-auth"), cpass)
        self.assertIsNone(req.get_header("Authorization"))

        # desks._http_probe also forwards X-Goldbach-Auth when no Bearer token is set
        probe_resp = MagicMock()
        probe_resp.__enter__.return_value.status = 200
        probe_resp.__enter__.return_value.headers = {"Content-Type": "application/json"}
        probe_resp.__enter__.return_value.read.return_value = b'{"tasks":[]}'
        with patch.object(desks, "urlopen", return_value=probe_resp) as mock_probe_open:
            status, _, _ = desks._http_probe(client, "/api/v1/tasks?desk=goldbach&limit=5&summary=1")
        self.assertEqual(status, 200)
        preq = mock_probe_open.call_args.args[0]
        self.assertEqual(preq.get_header("X-goldbach-auth"), cpass)
        self.assertIsNone(preq.get_header("Authorization"))


if __name__ == "__main__":
    unittest.main()
