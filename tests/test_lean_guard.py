"""Unit tests for goldbach_cli.core.lean_guard."""

from __future__ import annotations

import gzip
import tempfile
import unittest
from pathlib import Path

from goldbach_cli.core.lean_guard import (
    PreflightInputError,
    collect_submission_files,
    local_preflight,
    pack_gbdl_v2,
)


class LeanGuardTests(unittest.TestCase):
    def test_collect_single_file_and_directory_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            single = root / "Foo.lean"
            single.write_text("theorem foo : True := trivial\n", encoding="utf-8")
            got = collect_submission_files(single, "lean/Conjectures/Goldbach/Foo.lean")
            self.assertEqual(list(got.keys()), ["lean/Conjectures/Goldbach/Foo.lean"])

            pkg = root / "bundle"
            (pkg / "Foo").mkdir(parents=True)
            (pkg / "Foo.lean").write_text("theorem foo : True := trivial\n", encoding="utf-8")
            (pkg / "Foo" / "Helper.lean").write_text("def h := 1\n", encoding="utf-8")
            got_dir = collect_submission_files(pkg, "lean/Conjectures/Goldbach/Foo.lean")
            self.assertEqual(
                sorted(got_dir.keys()),
                [
                    "lean/Conjectures/Goldbach/Foo.lean",
                    "lean/Conjectures/Goldbach/Foo/Helper.lean",
                ],
            )

    def test_collect_repo_root_mode_and_ignores_unrelated_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            entry = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean"
            (repo / "lean" / "Conjectures" / "Cuts" / "Task43eedbd602c52072bc2f63c4" / "Sub").mkdir(parents=True)
            (repo / "lean" / "Conjectures" / "Goldbach").mkdir(parents=True)
            (repo / entry).write_text("theorem t : True := trivial\n", encoding="utf-8")
            (repo / "lean" / "Conjectures" / "Cuts" / "Task43eedbd602c52072bc2f63c4" / "Part1.lean").write_text(
                "def p1 := 1\n", encoding="utf-8"
            )
            (repo / "lean" / "Conjectures" / "Cuts" / "Task43eedbd602c52072bc2f63c4" / "Sub" / "Part2.lean").write_text(
                "def p2 := 2\n", encoding="utf-8"
            )
            (repo / "lean" / "Conjectures" / "Goldbach" / "Unrelated.lean").write_text(
                "def u := 0\n", encoding="utf-8"
            )

            got = collect_submission_files(repo, entry)
            self.assertEqual(
                sorted(got.keys()),
                [
                    "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean",
                    "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4/Part1.lean",
                    "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4/Sub/Part2.lean",
                ],
            )

    def test_collect_missing_path_raises(self) -> None:
        with self.assertRaises(PreflightInputError):
            collect_submission_files(Path("nonexistent_file_xyz.lean"), "lean/Foo.lean")

    def test_pack_gbdl_v2_header(self) -> None:
        packed = pack_gbdl_v2({"a.lean": b"theorem a : True := trivial\n"})
        raw = gzip.decompress(packed)
        self.assertTrue(raw.startswith(b"GBDL\x02"))

    def test_local_preflight_valid_and_invalid_cases(self) -> None:
        entry = "lean/Conjectures/Goldbach/Foo.lean"
        policy = {
            "forbidden_patterns": [r"\bsorry\b", r"\baxiom\b"],
        }
        good = {
            entry: (
                "import Mathlib.Tactic\n"
                "import Conjectures.Goldbach.Bar\n\n"
                "@[simp]\n"
                "theorem foo : True := by\n"
                "  trivial\n"
            ).encode("utf-8")
        }
        errs = local_preflight(
            good,
            entry_file=entry,
            kind="prove",
            task_imports=[],
            policy_doc=policy,
            verified_modules={"Conjectures.Goldbach.Bar"},
        )
        self.assertEqual(errs, [])

        bad = {
            entry: (
                "import Evil.Module\n"
                "theorem foo : True := by sorry\n"
            ).encode("utf-8")
        }
        bad_errs = local_preflight(
            bad,
            entry_file=entry,
            kind="prove",
            task_imports=[],
            policy_doc=policy,
            verified_modules=set(),
        )
        self.assertTrue(any("Evil.Module" in e for e in bad_errs))
        self.assertTrue(any("sorry" in e for e in bad_errs))


if __name__ == "__main__":
    unittest.main()
