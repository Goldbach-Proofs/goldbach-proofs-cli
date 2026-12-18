"""Check the same modulo spacing in standalone proofs and archived helpers."""

from __future__ import annotations

import unittest
from pathlib import Path

from goldbach_cli.archive_submit import validate_bundle
from goldbach_cli.lean_guard import local_check_proof


ENTRY = "lean/Conjectures/Goldbach/PercentCheck.lean"
HELPER = "lean/Conjectures/Goldbach/PercentCheck/Arithmetic.lean"


def proof(term: str) -> bytes:
    return (
        "import Mathlib\n"
        "theorem Conjectures.Goldbach.PercentCheck (n d : ℕ) :\n"
        f"    {term} = (n + 1) % d := rfl\n"
    ).encode()


class PercentSpacingTests(unittest.TestCase):
    def test_rejects_adjacent_tokens_in_both_paths(self):
        for term in ("(n + 1)%d", "(n + 1)% d", "(n + 1) %d", "(n + 1)%(d + 0)"):
            src = proof(term)
            with self.subTest(term=term, path="direct"):
                with self.assertRaisesRegex(SystemExit, "line 3: .*surrounded by spaces"):
                    local_check_proof(src, {}, Path("."))
            with self.subTest(term=term, path="archive"):
                with self.assertRaisesRegex(SystemExit, r"PercentCheck\.lean:3: .*surrounded by spaces"):
                    validate_bundle({ENTRY: src}, entry=ENTRY)

    def test_reports_helper_path_and_line(self):
        files = {
            ENTRY: (
                b"import Conjectures.Goldbach.PercentCheck.Arithmetic\n"
                b"theorem Conjectures.Goldbach.PercentCheck : True := trivial\n"
            ),
            HELPER: b"import Mathlib\ndef rem (d n : Nat) := (n + 1)%d\n",
        }
        with self.assertRaisesRegex(SystemExit, r"Arithmetic\.lean:2: .*surrounded by spaces"):
            validate_bundle(files, entry=ENTRY)

    def test_accepts_spaced_operator_and_function(self):
        for term in ("(n + 1) % d", "Nat.mod (n + 1) d"):
            with self.subTest(term=term):
                src = proof(term)
                local_check_proof(src, {}, Path("."))
                validate_bundle({ENTRY: src}, entry=ENTRY)

    def test_treats_line_breaks_as_whitespace(self):
        for term in ("(n + 1) %\n      d", "(n + 1)\n      % d"):
            with self.subTest(term=term):
                src = proof(term)
                local_check_proof(src, {}, Path("."))
                validate_bundle({ENTRY: src}, entry=ENTRY)

    def test_still_rejects_identifier_next_to_percent(self):
        src = proof("n%d")
        with self.assertRaises(SystemExit):
            local_check_proof(src, {}, Path("."))
        with self.assertRaises(SystemExit):
            validate_bundle({ENTRY: src}, entry=ENTRY)
