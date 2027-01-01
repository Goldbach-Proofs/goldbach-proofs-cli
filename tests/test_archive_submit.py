"""Unit tests for goldbach_cli.archive_submit and entrypoint."""

from __future__ import annotations

import gzip
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from urllib.parse import parse_qs, urlsplit
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import archive_submit, entrypoint, lean_guard, submissions


def _make_tar_gz(path: Path, files: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tf:
        for rel, data in files.items():
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def _make_zip(path: Path, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for rel, data in files.items():
            zf.writestr(rel, data)


class ArchiveSubmitTests(unittest.TestCase):
    def test_read_proof_source_rejects_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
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
                archive_submit.read_proof_source(folder)
            self.assertIn(str(link), str(ctx.exception))

    def test_read_tar_zip_and_directory_and_infer_gap(self) -> None:
        entry = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean"
        helper = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4/Part1.lean"
        payload = {
            entry: (
                b"import Mathlib\n"
                b"import Conjectures.Cuts.Task43eedbd602c52072bc2f63c4.Part1\n"
                b"theorem Conjectures.Cuts.Task43eedbd602c52072bc2f63c4 : True := trivial\n"
            ),
            helper: b"import Mathlib\ndef p1 := 1\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tgz = root / "proof.tar.gz"
            zp = root / "proof.zip"
            folder = root / "folder"
            _make_tar_gz(tgz, payload)
            _make_zip(zp, payload)
            for rel, data in payload.items():
                p = folder / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)

            for src in (tgz, zp, folder):
                got = archive_submit.read_proof_source(src)
                detected = archive_submit.detect_entry(got)
                self.assertEqual(detected, entry)
                mod = detected.removeprefix("lean/").removesuffix(".lean").replace("/", ".")
                self.assertEqual(
                    archive_submit.infer_gap_id(mod, "goldbach"),
                    "L-goldbach-cut-43eedbd602c52072bc2f63c4",
                )
                manifest, sha = archive_submit.validate_bundle(got, entry)
                self.assertEqual(len(manifest), 2)
                self.assertEqual(len(sha), 64)
                packed = archive_submit.pack_gbdl_v2(manifest, got)
                self.assertTrue(gzip.decompress(packed).startswith(b"GBDL\x02"))

    def test_validate_bundle_rejects_unreachable_and_cycle(self) -> None:
        entry = "lean/Conjectures/Goldbach/Main.lean"
        h1 = "lean/Conjectures/Goldbach/Main/H1.lean"
        h2 = "lean/Conjectures/Goldbach/Main/H2.lean"
        files = {
            entry: b"import Mathlib\ntheorem Main : True := trivial\n",
            h1: b"import Conjectures.Goldbach.Main.H2\n",
            h2: b"import Conjectures.Goldbach.Main.H1\n",
        }
        with self.assertRaises(SystemExit) as ctx:
            archive_submit.validate_bundle(files, entry)
        msg = str(ctx.exception)
        self.assertIn("unreachable", msg)

    def test_validate_bundle_enforces_128_kib_per_file_and_subdir_depth(self) -> None:
        entry = "lean/Conjectures/Goldbach/Sized.lean"
        oversized = (
            "import Mathlib\ntheorem Conjectures.Goldbach.Sized : True := trivial\n"
            + ("-- " + "a" * 76 + "\n") * 1700
        ).encode("utf-8")
        self.assertGreater(len(oversized), 128 * 1024)
        with self.assertRaises(SystemExit) as ctx:
            archive_submit.validate_bundle({entry: oversized}, entry)
        self.assertIn("128 KiB", str(ctx.exception))

        # Split across two <= 128 KiB files (> 128 KiB total) passes cleanly
        pad = ("-- " + "b" * 76 + "\n") * 1000  # ~80 KiB each
        h1 = "lean/Conjectures/Goldbach/Sized/PartA.lean"
        h2 = "lean/Conjectures/Goldbach/Sized/Sub/PartB.lean"
        split_files = {
            h1: ("import Mathlib\n" + pad + "lemma partA : True := trivial\n").encode("utf-8"),
            h2: ("import Mathlib\nimport Conjectures.Goldbach.Sized.PartA\n" + pad + "lemma partB : True := partA\n").encode("utf-8"),
            entry: b"import Mathlib\nimport Conjectures.Goldbach.Sized.Sub.PartB\ntheorem Conjectures.Goldbach.Sized : True := partB\n",
        }
        self.assertGreater(sum(len(v) for v in split_files.values()), 128 * 1024)
        manifest, _ = archive_submit.validate_bundle(split_files, entry)
        self.assertEqual(len(manifest), 3)

        # Helper subdir depth > 3 rejected
        too_deep = "lean/Conjectures/Goldbach/Sized/A/B/C/D/Leaf.lean"
        with self.assertRaises(SystemExit) as ctx_deep:
            archive_submit.validate_bundle(
                {
                    entry: b"import Mathlib\nimport Conjectures.Goldbach.Sized.A.B.C.D.Leaf\ntheorem Conjectures.Goldbach.Sized : True := trivial\n",
                    too_deep: b"import Mathlib\nlemma leaf : True := trivial\n",
                },
                entry,
            )
        self.assertIn("depth", str(ctx_deep.exception))

    def test_submit_gap_dry_run_via_cli(self) -> None:
        entry = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean"
        stmt = "1 + 1 = 2"
        files = {
            entry: f"import Mathlib\ntheorem Conjectures.Cuts.Task43eedbd602c52072bc2f63c4 : {stmt} := rfl\n".encode("utf-8")
        }
        with tempfile.TemporaryDirectory() as tmp:
            tgz = Path(tmp) / "bundle.tar.gz"
            _make_tar_gz(tgz, files)
            buf = io.StringIO()
            with (
                patch(
                    "goldbach_cli.archive_submit.desk",
                    return_value={"kind": "prove", "gap": {
                        "id": "L-goldbach-cut-43eedbd602c52072bc2f63c4", "file": entry,
                        "module": "Conjectures.Cuts.Task43eedbd602c52072bc2f63c4",
                        "statement": stmt, "claims_closed": False,
                    }},
                ),
                patch("sys.argv", ["goldbach_cli.py", "submit-gap", str(tgz), "--dry-run"]),
                redirect_stdout(buf),
            ):
                entrypoint.main()
            out = json.loads(buf.getvalue())
            self.assertTrue(out["dry_run"])
            self.assertEqual(out["preflight"], "PASS")
            self.assertEqual(out["gap"], "L-goldbach-cut-43eedbd602c52072bc2f63c4")
            self.assertEqual(out["kind"], "prove")
            self.assertTrue(out["statement_matched"])

    def test_submit_gap_reads_admin_policy_for_v3_archive(self) -> None:
        module = "Conjectures.Cuts.Task43eedbd602c52072bc2f63c4"
        entry = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean"
        files = {
            f"{entry[:-5]}/Part{i}.lean": f"def part{i} : Nat := {i}\n".encode()
            for i in range(128)
        }
        imports = "".join(f"import {module}.Part{i}\n" for i in range(128))
        files[entry] = (imports + f"theorem {module} : True := trivial\n").encode().ljust(131073, b" ")
        policy = {key: 20 * 1024 * 1024 for key in ("max_file_bytes", "max_bundle_bytes")}
        policy["max_bundle_files"] = 20479

        with tempfile.TemporaryDirectory() as tmp:
            tgz = Path(tmp) / "bundle.tar.gz"
            _make_tar_gz(tgz, files)
            buf = io.StringIO()
            with (
                patch(
                    "goldbach_cli.archive_submit._http_json",
                    side_effect=[(200, {
                        "task": {"id": "L-goldbach-cut-43eedbd602c52072bc2f63c4", "desk": "goldbach"},
                        "target_file": entry, "target_module": module, "statement": "True",
                    }), (200, policy)],
                ) as request,
                patch("sys.argv", ["goldbach_cli.py", "submit-gap", str(tgz), "--dry-run", "--v3-token", "test-admin"]),
                redirect_stdout(buf),
            ):
                entrypoint.main()
            request.assert_called_with(
                "GET",
                f"{archive_submit.SITE}/api/v1/policy",
                headers={"Authorization": "Bearer test-admin"},
            )
            self.assertEqual(json.loads(buf.getvalue())["file_count"], 129)

    def test_submit_gap_refute_multi_file_dry_run_and_target_check(self) -> None:
        gap_id = "L-goldbach-cut-43eedbd602c52072bc2f63c4"
        module = "Conjectures.Cuts.Refute0123456789abcdef01234567"
        entry = "lean/Conjectures/Cuts/Refute0123456789abcdef01234567.lean"
        helper = "lean/Conjectures/Cuts/Refute0123456789abcdef01234567/Witness.lean"
        stmt = "1 + 1 = 3"
        files = {
            entry: (
                "import Mathlib\n"
                "import Conjectures.Cuts.Refute0123456789abcdef01234567.Witness\n"
                f"theorem {module} : ¬ ({stmt}) := witness_refutes\n"
            ).encode("utf-8"),
            helper: f"import Mathlib\nlemma witness_refutes : ¬ ({stmt}) := by decide\n".encode("utf-8"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            tgz = Path(tmp) / "refute.tar.gz"
            _make_tar_gz(tgz, files)
            buf = io.StringIO()
            with (
                patch(
                    "goldbach_cli.archive_submit.desk",
                    return_value={
                        "gap": {
                            "id": gap_id,
                            "module": module,
                            "file": entry,
                            "statement": stmt,
                            "claims_closed": False,
                        },
                        "kind": "refute",
                    },
                ) as mock_desk,
                patch(
                    "sys.argv",
                    ["goldbach_cli.py", "submit-gap", str(tgz), "--gap", gap_id, "--kind", "refute", "--dry-run"],
                ),
                redirect_stdout(buf),
            ):
                entrypoint.main()
            mock_desk.assert_called_once_with("prepare-task", {"gap": gap_id, "kind": "refute"}, problem="goldbach")
            out = json.loads(buf.getvalue())
            self.assertTrue(out["dry_run"])
            self.assertEqual(out["preflight"], "PASS")
            self.assertEqual(out["gap"], gap_id)
            self.assertEqual(out["kind"], "refute")
            self.assertEqual(out["file_count"], 2)
            self.assertTrue(out["statement_matched"])

            # Wrong refute module name is caught during preflight
            with (
                patch(
                    "goldbach_cli.archive_submit.desk",
                    return_value={
                        "gap": {
                            "id": gap_id,
                            "module": "Conjectures.Cuts.Refuteffffffffffffffffffffffff",
                            "file": "lean/Conjectures/Cuts/Refuteffffffffffffffffffffffff.lean",
                            "statement": stmt,
                            "claims_closed": False,
                        },
                        "kind": "refute",
                    },
                ),
                patch(
                    "sys.argv",
                    ["goldbach_cli.py", "submit-gap", str(tgz), "--gap", gap_id, "--kind", "refute", "--dry-run"],
                ),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    entrypoint.main()
            self.assertIn("refute target mismatch", str(ctx.exception))

    def test_single_file_uses_committed_source_on_crlf_checkout(self) -> None:
        entry = "lean/Conjectures/Goldbach/Example.lean"
        module = "Conjectures.Goldbach.Example"
        gap = {"file": entry, "module": module, "imports": []}
        source = f"import Mathlib\ntheorem {module} : True := trivial\n".encode()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repo).strip()

            git("init", "-q")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "Test")
            (repo / ".gitattributes").write_bytes(b"*.lean text eol=crlf\n")
            git("add", ".gitattributes")
            git("commit", "-q", "-m", "base")
            base = git("rev-parse", "HEAD").decode()
            work_file = repo / entry
            work_file.parent.mkdir(parents=True)
            work_file.write_bytes(source.replace(b"\n", b"\r\n"))
            git("add", entry)
            git("commit", "-q", "-m", "add proof")
            head = git("rev-parse", "HEAD").decode()
            self.assertEqual(git("status", "--porcelain"), b"")
            self.assertIn(b"\r\n", work_file.read_bytes())
            blob = subprocess.check_output(["git", "cat-file", "blob", f"{head}:{entry}"], cwd=repo)
            self.assertEqual(blob, source)
            self.assertEqual(lean_guard.read_submission_sources(repo, base, head, gap, "prove"),
                             {entry: blob})

            # A sparse checkout can legitimately omit the file from disk.
            git("update-index", "--skip-worktree", entry)
            work_file.unlink()
            self.assertEqual(git("status", "--porcelain"), b"")
            self.assertEqual(lean_guard.read_submission_sources(repo, base, head, gap, "prove"),
                             {entry: blob})

    def test_guard_rejects_crlf_in_committed_proof(self) -> None:
        with self.assertRaisesRegex(SystemExit, "LF"):
            lean_guard.local_check_proof(b"import Mathlib\r\ntheorem exampleOk : True := trivial\r\n",
                                         {"imports": []}, Path("."))

    def test_lean_guard_allows_multi_file_refute_and_rejects_cut(self) -> None:
        module = "Conjectures.Cuts.Refute0123456789abcdef01234567"
        entry = "lean/Conjectures/Cuts/Refute0123456789abcdef01234567.lean"
        helper = "lean/Conjectures/Cuts/Refute0123456789abcdef01234567/Part1.lean"
        files = {
            entry: (
                "import Mathlib\n"
                "import Conjectures.Cuts.Refute0123456789abcdef01234567.Part1\n"
                f"theorem {module} : Not False := part1\n"
            ).encode("utf-8"),
            helper: b"import Mathlib\nlemma part1 : Not False := fun h => h\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "README.md").write_text("init\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
            base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            for rel, data in files.items():
                p = repo / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "refute bundle"], cwd=repo, check=True)
            head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            gap = {"file": entry, "module": module, "imports": []}
            got = lean_guard.read_submission_sources(repo, base, head, gap, "refute")
            self.assertEqual(set(got.keys()), set(files.keys()))
            with self.assertRaises(SystemExit):
                lean_guard.read_submission_sources(repo, base, head, gap, "cut")

    def test_submit_gap_telemetry_in_http_payloads(self) -> None:
        module = "Conjectures.Cuts.Task43eedbd602c52072bc2f63c4"
        entry = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean"
        source = f"import Mathlib\ntheorem {module} : True := trivial\n".encode()
        gap = {"id": "L-goldbach-cut-43eedbd602c52072bc2f63c4", "module": module, "file": entry, "statement": "True"}
        fields = {"reasoning_effort", "token_usage", "task_time_ms"}
        cases = [
            (["--reasoning-effort", "high", "--token-usage", "0", "--task-time-ms", "42"],
             {"reasoning_effort": "high", "token_usage": 0, "task_time_ms": 42}),
            (["--reasoning-effort", "unknown", "--token-usage", "unknown", "--task-time-ms", "unknown"],
             dict.fromkeys(fields)),
            (["--token-usage", "unknown", "--task-time-ms", "0"], {"token_usage": None, "task_time_ms": 0}),
            (["--token-usage", str(2**63 - 1), "--task-time-ms", str(2**63 - 1)],
             {"token_usage": 2**63 - 1, "task_time_ms": 2**63 - 1}),
        ]
        for v3 in (False, True):
            for flags, expected in cases:
                with self.subTest(v3=v3, flags=flags), tempfile.TemporaryDirectory() as tmp:
                    tgz = Path(tmp) / "proof.tar.gz"
                    _make_tar_gz(tgz, {entry: source})
                    argv = ["goldbach_cli.py", "submit-gap", str(tgz), "--model", "m1", "--compile-profile", "8j1t"]
                    if v3:
                        argv += ["--v3-token", "test-token"]

                    def open_request(request, timeout):
                        if request.full_url.endswith("/api/desk/prepare-task"):
                            return io.BytesIO(json.dumps({"gap": gap}).encode())
                        return io.BytesIO(b'{"already_received": true, "submission_id": "demo"}')

                    with (
                        patch("sys.argv", argv + flags),
                        patch("goldbach_cli.archive_submit._http_json", side_effect=[
                            (200, {"task": gap, "target_file": entry, "target_module": module}), (200, {}),
                        ]),
                        patch("goldbach_cli.archive_submit._resolve_handle", return_value="alice"),
                        patch("goldbach_cli.archive_submit.ensure_contributor_pass", return_value="test-pass"),
                        patch("urllib.request.build_opener") as build_opener,
                        redirect_stdout(io.StringIO()),
                        redirect_stderr(io.StringIO()),
                    ):
                        opener = build_opener.return_value
                        opener.open.side_effect = open_request
                        entrypoint.main()

                    request = opener.open.call_args.args[0]
                    self.assertEqual(request.get_method(), "POST")
                    if v3:
                        url = urlsplit(request.full_url)
                        self.assertTrue(url.path.endswith("/api/v1/submissions"))
                        self.assertEqual(request.get_header("Content-type"), "application/gzip")
                        self.assertEqual(request.data, tgz.read_bytes())
                        meta = {key: values[0] for key, values in parse_qs(url.query).items()}
                        self.assertEqual(meta["compile_profile"], "8j1t")
                        self.assertEqual(meta["usage_version"], "1")
                        expected = {k: "unknown" if v is None else str(v) for k, v in expected.items()}
                    else:
                        self.assertTrue(request.full_url.endswith("/api/desk/submit-direct"))
                        body = json.loads(request.data)
                        self.assertFalse(fields.intersection(body))
                        meta = body["agent"]
                        self.assertEqual(meta["usage_version"], 1)
                    self.assertEqual(meta["model"], "m1")
                    self.assertEqual({key: meta[key] for key in fields.intersection(meta)}, expected)

    def test_missing_usage_rejected_before_network_or_git(self) -> None:
        for command in (["submit"], ["submit", "7"], ["submit", "proof.lean"], ["submit-gap", "proof.zip"],
                        ["v3", "submit", "L-erdos-demo", "proof.lean", "--skip-preflight"]):
            for extra in ([], ["--token-usage", "0"], ["--task-time-ms", "unknown"]):
                with (
                    self.subTest(command=command, extra=extra),
                    patch("sys.argv", ["goldbach_cli.py", *command, *extra]),
                    patch.object(entrypoint, "command", side_effect=AssertionError),
                    patch.object(entrypoint, "submit_gap_archive", side_effect=AssertionError),
                    patch("goldbach_cli.v3_control.build_client", side_effect=AssertionError),
                    redirect_stderr(io.StringIO()) as err,
                    self.assertRaises(SystemExit) as failure,
                ):
                    entrypoint.main()
                self.assertEqual(failure.exception.code, 2)
                for flag in ("--token-usage", "--task-time-ms"):
                    if flag not in extra:
                        self.assertIn(flag, err.getvalue())

    def test_submit_gap_rejects_invalid_telemetry(self) -> None:
        for flag, value in (
            ("--reasoning-effort", "extreme"),
            ("--token-usage", "-1"),
            ("--token-usage", "1.5"),
            ("--task-time-ms", "-1"),
            ("--task-time-ms", "NaN"),
            ("--token-usage", str(2**63)),
            ("--task-time-ms", str(2**63)),
        ):
            with (
                self.subTest(flag=flag, value=value),
                patch("sys.argv", ["goldbach_cli.py", "submit-gap", "unused.tar.gz", flag, value]),
                patch("goldbach_cli.entrypoint.submit_gap_archive") as submit,
                redirect_stderr(io.StringIO()) as err,
                self.assertRaises(SystemExit) as failure,
            ):
                entrypoint.main()
            submit.assert_not_called()
            self.assertEqual(failure.exception.code, 2)
            self.assertIn(f"argument {flag}:", err.getvalue())

    def test_legacy_submit_telemetry_and_same_head_retry(self) -> None:
        file = "lean/Conjectures/Goldbach/Demo.lean"
        head = "a" * 40
        base_agent = {"model": "demo", "harness": "codex", "harness_version": "v1"}
        telemetry = {"usage_version": 1, "reasoning_effort": "high", "token_usage": None, "task_time_ms": 0}
        flags = ["--reasoning-effort", "high", "--token-usage", "unknown", "--task-time-ms", "0"]
        for private in (False, True):
            with self.subTest(private=private), tempfile.TemporaryDirectory() as tmp:
                lease = Path(tmp) / "goldbach-lease.json"
                state = {"branch": "proof", "handle": "alice", "base": "base", "token": "fake-token",
                         "gap": {"id": "L-goldbach-demo", "file": file}}
                lease.write_text(json.dumps(state), encoding="utf-8")
                pr = {"state": "open", "user": {"login": "alice"}, "head": {"sha": head},
                      "base": {"ref": "main", "repo": {"full_name": submissions.REPO, "default_branch": "main"}},
                      "changed_files": 1}
                argv = ["goldbach_cli.py", "submit", "--model", "DEMO", "--harness", "codex",
                        "--harness-version", "V1", "--force-model"] + ([] if private else ["7"])

                def run(extra, argv=argv):
                    with patch("sys.argv", argv + extra):
                        entrypoint.main()

                with (
                    patch.dict("os.environ", {}, clear=True),
                    patch.object(entrypoint, "command", return_value=tmp),
                    patch.object(submissions, "current_branch", return_value="proof"),
                    patch.object(submissions, "authenticated_login", return_value="alice"),
                    patch.object(submissions, "command", side_effect=lambda *args, pr=pr: {
                        "status": "", "rev-parse": tmp if args[-1] == "--show-toplevel" else head,
                        "api": json.dumps(pr),
                    }[args[1]]),
                    patch.object(submissions.subprocess, "check_output", return_value=f"A\0{file}\0"),
                    patch.object(submissions.subprocess, "run"),
                    patch.object(submissions, "read_submission_sources", return_value={file: b"lean"}),
                    patch.object(submissions, "ensure_contributor_pass", return_value="fake-pass"),
                    patch.object(entrypoint, "lint_model_id", return_value=([], [], None)),
                    patch("urllib.request.build_opener") as build_opener,
                    redirect_stdout(io.StringIO()),
                    redirect_stderr(io.StringIO()),
                ):
                    opener = build_opener.return_value.open
                    opener.side_effect = lambda *a, **kw: io.BytesIO(
                        b'{"submission_id":"demo","already_received":true}'
                    )
                    expected = base_agent | telemetry
                    for attempt, extra in enumerate((flags, flags[2:], flags)):
                        run(extra)
                        request = opener.call_args.args[0]
                        self.assertTrue(request.full_url.endswith("/api/desk/submit"))
                        self.assertEqual(request.get_header("Content-type"), "application/json")
                        body = json.loads(request.data)
                        self.assertEqual(body["agent"], expected)
                        self.assertFalse(telemetry.keys() & body.keys())
                        state = json.loads(lease.read_text(encoding="utf-8"))
                        self.assertEqual(state["agent"], expected)
                        if attempt == 1:  # Recover a pre-v1 receipt after upgrading.
                            state["agent"].pop("usage_version")
                            state["agent"].pop("token_usage")
                        state.pop("requested")  # Simulate an incomplete final step on retry.
                        lease.write_text(json.dumps(state), encoding="utf-8")
                    with self.assertRaisesRegex(SystemExit, "metadata is frozen"):
                        run(["--reasoning-effort", "unknown", *flags[2:]])
                    with self.assertRaisesRegex(SystemExit, "metadata is frozen"):
                        run(["--token-usage", "1", "--task-time-ms", "0"])
                    self.assertEqual(opener.call_count, 3)

    def test_submit_gap_inflight_resubmit_rotates_token_and_supports_cancel(self) -> None:
        from goldbach_cli.http_auth import DeskRefusal

        gap_id = "L-goldbach-cut-43eedbd602c52072bc2f63c4"
        module = "Conjectures.Cuts.Task43eedbd602c52072bc2f63c4"
        entry = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean"
        stmt = "1 + 1 = 2"

        class _FakeResp:
            def __init__(self, payload: dict) -> None:
                self._raw = json.dumps(payload).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _FakeOpener:
            def open(self, req, timeout=300):
                return _FakeResp({"received": True, "job_id": "job_new", "superseded": ["sub_old"]})

        with tempfile.TemporaryDirectory() as tmp:
            tgz = Path(tmp) / "proof.tar.gz"
            _make_tar_gz(
                tgz,
                {entry: f"import Mathlib\ntheorem {module} : {stmt} := rfl\n".encode("utf-8")},
            )
            seen_tokens: list[str] = []
            cancel_calls: list[tuple[str, dict]] = []
            sub_counter = {"n": 0}

            def fake_desk(action, body, token=None, problem="goldbach", auth_pass=None):
                if action == "prepare-task":
                    return {"gap": {"id": gap_id, "module": module, "file": entry, "statement": stmt}}
                if action == "submit-direct":
                    if token == "legacy-conflict-token-0000000000000000000000":
                        raise DeskRefusal("submit-direct", 409, "submission_key_conflict")
                    seen_tokens.append(token)
                    sub_counter["n"] += 1
                    return {
                        "submitted": True,
                        "submission_id": f"sub_{sub_counter['n']}",
                        "points": 100,
                        "upload_url": "https://example.invalid/api/v1/desk-upload",
                        "upload_ticket": "tkt",
                    }
                if action == "cancel":
                    cancel_calls.append((token, body))
                    return {"cancelled": True, "gap": gap_id, "submission_id": f"sub_{sub_counter['n']}"}
                raise AssertionError(f"unexpected desk action {action}")

            with (
                patch("goldbach_cli.archive_submit._resolve_handle", return_value="alice"),
                patch("goldbach_cli.archive_submit.ensure_contributor_pass", return_value="u1.1.alice.9999999999." + "0" * 64),
                patch("goldbach_cli.archive_submit.desk", side_effect=fake_desk),
                patch("goldbach_cli.archive_submit.urllib.request.build_opener", return_value=_FakeOpener()),
            ):
                # 1. Legacy state file hitting 409 submission_key_conflict auto-rotates token and succeeds
                state_file = Path(tmp) / f".submit-state-{gap_id}.json"
                state_file.write_text(
                    json.dumps({"token": "legacy-conflict-token-0000000000000000000000", "submission_id": "sub_legacy"}),
                    encoding="utf-8",
                )
                buf1 = io.StringIO()
                with (
                    patch("sys.argv", ["goldbach_cli.py", "submit-gap", str(tgz), "--model", "m1", "--harness", "codex", "--compile-profile", "8j1t", "--token-usage", "1", "--task-time-ms", "2"]),
                    redirect_stdout(buf1),
                ):
                    entrypoint.main()
                out1 = json.loads(buf1.getvalue())
                self.assertTrue(out1["submitted"])
                self.assertEqual(out1["submission_id"], "sub_1")
                self.assertEqual(out1["replaced_submission_id"], "sub_legacy")
                self.assertEqual(len(seen_tokens), 1)

                # 2. Same proof archive, switching --compile-profile to 2j1t auto-rotates token without needing --replace
                buf2 = io.StringIO()
                with (
                    patch("sys.argv", ["goldbach_cli.py", "submit-gap", str(tgz), "--model", "m1", "--harness", "codex", "--compile-profile", "2j1t", "--token-usage", "1", "--task-time-ms", "2"]),
                    redirect_stdout(buf2),
                ):
                    entrypoint.main()
                out2 = json.loads(buf2.getvalue())
                self.assertEqual(out2["submission_id"], "sub_2")
                self.assertEqual(out2["replaced_submission_id"], "sub_1")
                self.assertEqual(len(seen_tokens), 2)
                self.assertNotEqual(seen_tokens[0], seen_tokens[1])

                # 3. Explicit --cancel cancels the latest active submission token
                buf3 = io.StringIO()
                with (
                    patch("sys.argv", ["goldbach_cli.py", "submit-gap", str(tgz), "--cancel"]),
                    redirect_stdout(buf3),
                ):
                    entrypoint.main()
                out3 = json.loads(buf3.getvalue())
                self.assertTrue(out3["cancelled"])
                self.assertEqual(len(cancel_calls), 1)
                self.assertEqual(cancel_calls[0][0], seen_tokens[1])
                self.assertEqual(cancel_calls[0][1]["gap"], gap_id)


if __name__ == "__main__":
    unittest.main()
