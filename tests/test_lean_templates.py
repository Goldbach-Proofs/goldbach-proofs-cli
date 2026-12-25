"""Lean templates and preflight must agree on LF, including on Windows."""

from __future__ import annotations

import argparse
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import archive_submit, catalogue, v3_control


class LeanTemplateTests(unittest.TestCase):
    def test_prepare_preserves_template_bytes(self) -> None:
        template = "import Mathlib\n\ntheorem Demo : (0 : ℕ) = 0 := by\n  rfl\n"
        with tempfile.TemporaryDirectory() as tmp, patch.object(v3_control, "build_client") as build:
            build.return_value.request.return_value = {
                "task": {"id": "L-demo", "statement": "(0 : ℕ) = 0"},
                "target_file": "lean/Conjectures/Goldbach/Demo.lean",
                "target_module": "Conjectures.Goldbach.Demo",
                "template": template,
            }
            args = argparse.Namespace(task_id="L-demo", kind="prove", out=tmp)
            with redirect_stdout(io.StringIO()):
                v3_control.cmd_prepare(args)
            self.assertEqual((Path(tmp) / "Demo.lean").read_bytes(), template.encode("utf-8"))

    def test_claim_writes_lf_without_overwriting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "lean" / "Demo.lean"
            gap = {"module": "Demo", "file": str(target), "statement": "(0 : ℕ) = 0"}
            catalogue.write_template(gap, "prove")
            self.assertEqual(target.read_bytes(), catalogue.template_text(gap, "prove").encode("utf-8"))
            with self.assertRaises(FileExistsError):
                catalogue.write_template(gap, "prove")

    def test_preflight_reports_cr_in_each_lean_file(self) -> None:
        entry = "lean/Conjectures/Goldbach/Demo.lean"
        helper = "lean/Conjectures/Goldbach/Demo/Part.lean"
        clean = {
            entry: b"import Conjectures.Goldbach.Demo.Part\ntheorem Conjectures.Goldbach.Demo : True := trivial\n",
            helper: b"import Mathlib\ndef value : Nat := 1\n",
        }

        def preflight(files: dict[str, bytes]) -> list[str]:
            return v3_control.local_preflight(
                files, entry_file=entry, kind="prove", task_imports=[], policy_doc={}, verified_modules=set(),
            )

        self.assertEqual(preflight(clean), [])
        archive_submit.validate_bundle(clean, entry)
        for path, ending in ((entry, b"\r\n"), (helper, b"\r")):
            files = {**clean, path: clean[path].replace(b"\n", ending)}
            with self.subTest(path=path, check="v3"):
                errors = preflight(files)
                self.assertTrue(any(path in e and "LF" in e for e in errors), errors)
            with self.subTest(path=path, check="archive"):
                with self.assertRaises(SystemExit) as ctx:
                    archive_submit.validate_bundle(files, entry)
                self.assertIn(path, str(ctx.exception))
                self.assertIn("LF", str(ctx.exception))
