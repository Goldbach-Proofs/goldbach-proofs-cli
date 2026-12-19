"""Import-policy tests for trusted ResearchSupport.Numerics modules in the standalone CLI guard."""

from __future__ import annotations

import unittest
from pathlib import Path

from goldbach_cli import lean_guard
from goldbach_cli.lean_guard import local_check_proof


def _proof(*imports: str) -> bytes:
    header = "".join(f"import {m}\n" for m in imports)
    return (header + "theorem Conjectures.Goldbach.TestGuard : True := trivial\n").encode("utf-8")


class NumericsImportGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(".")  # base modules are accepted before any repo lookup
        self.gap = {
            "module": "Conjectures.Goldbach.TestGuard",
            "file": "lean/Conjectures/Goldbach/TestGuard.lean",
            "imports": [],
        }

    def test_numerics_modules_are_base_allowed_without_task_imports(self) -> None:
        modules = (
            "ResearchSupport.Numerics.PsiBethe",
            "ResearchSupport.Numerics.ButheTable1",
            "ResearchSupport.Numerics.ApPsiBmor",
            "ResearchSupport.Numerics.ApPsiBmorSqrt",
            "ResearchSupport.Numerics.BmorPerQ",
            "ResearchSupport.Numerics.BklnwTable8",
            "ResearchSupport.Numerics.Sub.DeepModule",
        )
        for module in modules:
            with self.subTest(module=module):
                self.assertTrue(lean_guard.import_allowed(module, task_imports=(), bundle_modules=()))
                local_check_proof(_proof(module), self.gap, self.repo)

    def test_numerics_lookalikes_are_refused(self) -> None:
        modules = (
            "ResearchSupport.Numerics",
            "ResearchSupport.NumericsX",
            "ResearchSupport.NumericsX.PsiBethe",
            "ResearchSupport.NumericsOther.PsiBethe",
            "ResearchSupport.NumericsExtra",
            "ResearchSupport.PsiBethe",
            "Conjectures.Unregistered",
        )
        for module in modules:
            with self.subTest(module=module):
                self.assertFalse(lean_guard.import_allowed(module, task_imports=(), bundle_modules=()))
                with self.assertRaises(SystemExit) as cm:
                    local_check_proof(_proof(module), self.gap, self.repo)
                self.assertIn("not allowed", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
