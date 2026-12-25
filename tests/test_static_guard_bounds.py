"""Unit tests for unified static guard bounds, tactic proof-bomb checks, and merged `submit` entrypoint."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import entrypoint, lean_guard, submissions, v3_control
from goldbach_cli.archive_submit import validate_bundle


def _run_preflight(src: str) -> None:
    entry = "lean/Conjectures/Goldbach/TestGuard.lean"
    validate_bundle(
        {entry: src.encode("utf-8")},
        entry=entry,
        expected_statement="",
    )


class StaticGuardBoundsTests(unittest.TestCase):
    def test_preflight_set_option_bounds(self) -> None:
        _run_preflight(
            "import Mathlib\nset_option maxHeartbeats 0 in\ntheorem Conjectures.Goldbach.TestGuard : True := trivial\n"
        )
        _run_preflight(
            "import Mathlib\nset_option maxHeartbeats 1000000000 in\ntheorem Conjectures.Goldbach.TestGuard : True := trivial\n"
        )
        _run_preflight(
            "import Mathlib\nset_option maxRecDepth 2000000 in\ntheorem Conjectures.Goldbach.TestGuard : True := trivial\n"
        )
        _run_preflight(
            "import Mathlib\nset_option synthInstance.maxHeartbeats 500000 in\ntheorem Conjectures.Goldbach.TestGuard : True := trivial\n"
        )
        _run_preflight(
            "import Mathlib\nset_option synthInstance.maxSize 2048 in\ntheorem Conjectures.Goldbach.TestGuard : True := trivial\n"
        )

        for bad_opt in (
            "set_option maxHeartbeats 1000000001 in",
            "set_option maxRecDepth 0 in",
            "set_option maxRecDepth 2000001 in",
            "set_option synthInstance.maxHeartbeats 0 in",
            "set_option synthInstance.maxSize 0 in",
            "set_option synthInstance.maxSize 2049 in",
        ):
            with self.assertRaises(SystemExit) as cm:
                _run_preflight(
                    f"import Mathlib\n{bad_opt}\ntheorem Conjectures.Goldbach.TestGuard : True := trivial\n"
                )
            self.assertIn("out of allowed range", str(cm.exception))

    def test_preflight_tactic_bomb(self) -> None:
        with self.assertRaises(SystemExit) as cm:
            _run_preflight(
                "import Mathlib\n"
                "theorem Conjectures.Goldbach.TestGuard (n : Nat) : True := by\n"
                "  interval_cases n <;> try decide\n"
            )
        self.assertIn("proof-bomb", str(cm.exception))

        # decide +kernel and comments must pass
        _run_preflight(
            "import Mathlib\n"
            "-- avoid interval_cases n <;> try decide\n"
            "theorem Conjectures.Goldbach.TestGuard (n : Nat) : True := by\n"
            "  interval_cases n <;> try decide +kernel\n"
        )

    def test_lean_guard_enforces_set_option_bounds_and_tactic_bomb(self) -> None:
        gap = {"module": "Conjectures.Goldbach.TestGuard", "imports": []}
        repo_root = Path(".")

        # Out-of-range set_option is blocked in Git-branch local_check_proof too
        with self.assertRaises(SystemExit) as cm:
            lean_guard.local_check_proof(
                (
                    "import Mathlib\n"
                    "set_option maxHeartbeats 1000000001 in\n"
                    "theorem Conjectures.Goldbach.TestGuard : True := trivial\n"
                ).encode("utf-8"),
                gap,
                repo_root,
            )
        self.assertIn("out of allowed range", str(cm.exception))

        # Proof-bomb pattern is blocked in Git-branch local_check_proof
        with self.assertRaises(SystemExit) as cm:
            lean_guard.local_check_proof(
                (
                    "import Mathlib\n"
                    "theorem Conjectures.Goldbach.TestGuard (n : Nat) : True := by\n"
                    "  fin_cases n <;> try decide\n"
                ).encode("utf-8"),
                gap,
                repo_root,
            )
        self.assertIn("proof-bomb", str(cm.exception))

        # decide +kernel passes
        lean_guard.local_check_proof(
            (
                "import Mathlib\n"
                "theorem Conjectures.Goldbach.TestGuard (n : Nat) : True := by\n"
                "  fin_cases n <;> try decide +kernel\n"
            ).encode("utf-8"),
            gap,
            repo_root,
        )

    def test_v3_local_preflight_enforces_tactic_bomb_and_option_bounds(self) -> None:
        entry = "lean/Conjectures/Goldbach/TestGuard.lean"
        bad_src = (
            "import Mathlib\n"
            "set_option maxRecDepth 2000001 in\n"
            "theorem Conjectures.Goldbach.TestGuard (n : Nat) : True := by\n"
            "  interval_cases n <;> try decide\n"
        ).encode("utf-8")
        errs = v3_control.local_preflight(
            {entry: bad_src},
            entry_file=entry,
            kind="prove",
            task_imports=[],
            policy_doc={},
            verified_modules=set(),
        )
        self.assertTrue(any("out of allowed range" in e for e in errs))
        self.assertTrue(any("proof-bomb" in e for e in errs))

    def test_unified_submit_supports_archive_single_file_and_git_dry_run(self) -> None:
        module = "Conjectures.Cuts.Task43eedbd602c52072bc2f63c4"
        entry = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean"
        stmt = "1 + 1 = 2"
        valid_src = f"import Mathlib\ntheorem {module} : {stmt} := rfl\n".encode("utf-8")
        bomb_src = (
            f"import Mathlib\ntheorem {module} (n : Nat) : {stmt} := by\n"
            "  interval_cases n <;> try decide\n"
        ).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Unified `submit ./proof.tar.gz --dry-run`
            tgz = root / "proof.tar.gz"
            with tarfile.open(tgz, "w:gz") as tf:
                info = tarfile.TarInfo(name=entry)
                info.size = len(valid_src)
                tf.addfile(info, io.BytesIO(valid_src))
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
                patch("sys.argv", ["goldbach_cli.py", "submit", str(tgz), "--dry-run"]),
                redirect_stdout(buf),
            ):
                entrypoint.main()
            out = json.loads(buf.getvalue())
            self.assertTrue(out["dry_run"])
            self.assertEqual(out["preflight"], "PASS")
            self.assertEqual(out["gap"], "L-goldbach-cut-43eedbd602c52072bc2f63c4")

            # 2. Unified `submit <single .lean file> --dry-run`
            lean_file = root / entry
            lean_file.parent.mkdir(parents=True, exist_ok=True)
            lean_file.write_bytes(valid_src)
            buf_file = io.StringIO()
            with (
                patch(
                    "goldbach_cli.archive_submit.desk",
                    return_value={"kind": "prove", "gap": {
                        "id": "L-goldbach-cut-43eedbd602c52072bc2f63c4", "file": entry,
                        "module": "Conjectures.Cuts.Task43eedbd602c52072bc2f63c4",
                        "statement": stmt, "claims_closed": False,
                    }},
                ),
                patch("sys.argv", ["goldbach_cli.py", "submit", str(lean_file), "--dry-run"]),
                redirect_stdout(buf_file),
            ):
                entrypoint.main()
            out_file = json.loads(buf_file.getvalue())
            self.assertTrue(out_file["dry_run"])
            self.assertEqual(out_file["preflight"], "PASS")
            self.assertEqual(out_file["entry_file"], entry)

            # 3. Unified `submit --dry-run` in a Git branch enforces static preflight (no --model/--harness needed)
            repo = root / "git_repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "README.md").write_text("init\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
            base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
            branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, text=True).strip()

            target = repo / entry
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bomb_src)
            subprocess.run(["git", "add", entry], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "bomb proof"], cwd=repo, check=True)
            head_bomb = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            git_dir = repo / ".git"
            lease_path = git_dir / "goldbach-lease.json"
            lease_path.write_text(
                json.dumps({
                    "branch": branch,
                    "handle": "alice",
                    "base": base,
                    "token": "fake-token",
                    "problem": "goldbach",
                    "gap": {"id": "L-goldbach-cut-43eedbd602c52072bc2f63c4", "module": module, "file": entry, "imports": []},
                }),
                encoding="utf-8",
            )

            with (
                patch.object(entrypoint, "command", return_value=str(git_dir)),
                patch.object(submissions, "current_branch", return_value=branch),
                patch.object(
                    submissions,
                    "command",
                    side_effect=lambda *a: {"status": "", "rev-parse": str(repo) if a[-1] == "--show-toplevel" else head_bomb}[a[1]],
                ),
                patch("sys.argv", ["goldbach_cli.py", "submit", "--dry-run"]),
            ):
                with self.assertRaises(SystemExit) as cm:
                    entrypoint.main()
                self.assertIn("proof-bomb", str(cm.exception))

            # Fix the proof and retry `submit --dry-run` -> PASS
            target.write_bytes(valid_src)
            subprocess.run(["git", "add", entry], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "clean proof"], cwd=repo, check=True)
            head_ok = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            buf_git = io.StringIO()
            with (
                patch.object(entrypoint, "command", return_value=str(git_dir)),
                patch.object(submissions, "current_branch", return_value=branch),
                patch.object(
                    submissions,
                    "command",
                    side_effect=lambda *a: {"status": "", "rev-parse": str(repo) if a[-1] == "--show-toplevel" else head_ok}[a[1]],
                ),
                patch("sys.argv", ["goldbach_cli.py", "submit", "--dry-run"]),
                redirect_stdout(buf_git),
            ):
                entrypoint.main()
            out_git = json.loads(buf_git.getvalue())
            self.assertTrue(out_git["dry_run"])
            self.assertEqual(out_git["preflight"], "PASS")
            self.assertEqual(out_git["file_count"], 1)

    def test_leck_check_single_file_and_module_enforce_static_guards(self) -> None:
        from goldbach_cli import entrypoint, leck_preflight

        with tempfile.TemporaryDirectory() as tmp:
            lean_dir = Path(tmp) / "lean"
            lean_dir.mkdir()
            (lean_dir / "lakefile.toml").write_text('name = "goldbach"\n', encoding="utf-8")
            mod = "Conjectures.Goldbach.SingleCheck"
            lean_file = lean_dir / "Conjectures" / "Goldbach" / "SingleCheck.lean"
            lean_file.parent.mkdir(parents=True, exist_ok=True)
            lean_file.write_text(
                "import Mathlib\n"
                "theorem Conjectures.Goldbach.SingleCheck (n : Nat) : True := by\n"
                "  interval_cases n <;> try decide\n",
                encoding="utf-8",
            )
            for target_arg in (str(lean_file), mod):
                with (
                    patch.object(leck_preflight, "run_leck_preflight") as mock_run,
                    patch("sys.argv", ["goldbach_cli.py", "leck", "check", target_arg, "--project", str(lean_dir), "--no-expect"]),
                ):
                    with self.assertRaises(SystemExit) as cm:
                        entrypoint.main()
                    msg = str(cm.exception)
                    self.assertIn("proof-bomb", msg)
                    self.assertIn("split large ranges", msg)
                    mock_run.assert_not_called()

            lean_file.write_text(
                "import Mathlib\n"
                "set_option maxRecDepth 0 in\n"
                "theorem Conjectures.Goldbach.SingleCheck : True := trivial\n",
                encoding="utf-8",
            )
            with (
                patch.object(leck_preflight, "run_leck_preflight") as mock_run,
                patch("sys.argv", ["goldbach_cli.py", "leck", "check", mod, "--project", str(lean_dir), "--no-expect"]),
            ):
                with self.assertRaises(SystemExit) as cm:
                    entrypoint.main()
                self.assertIn("out of allowed range", str(cm.exception))
                mock_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
