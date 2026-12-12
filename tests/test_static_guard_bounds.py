"""Unit tests for zero-FP set_option bounds and proof-bomb preflight checks in archive_submit."""

from __future__ import annotations

import unittest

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


if __name__ == "__main__":
    unittest.main()
