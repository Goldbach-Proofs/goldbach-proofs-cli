"""Check the same Lean header in Git, folder, v3 and Leck workflows."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from goldbach_cli import archive_submit, catalogue, lean_guard, leck_preflight, v3_control


MOD = "Conjectures.Goldbach.Sample"
ENTRY = "lean/Conjectures/Goldbach/Sample.lean"
THM = f"theorem {MOD} : True := trivial\n"


class LeanImportTests(unittest.TestCase):
    def check(self, source, *, allowed=(), expected=None):
        raw = source.encode()
        gap = {"imports": list(allowed), "module": MOD, "file": ENTRY}
        with tempfile.TemporaryDirectory() as tmp:
            checks = (
                lambda: lean_guard.local_check_proof(raw, gap, Path(tmp)),
                lambda: archive_submit.validate_bundle({ENTRY: raw}, ENTRY, task_imports=list(allowed)),
            )
            for check in checks:
                if expected:
                    with self.assertRaisesRegex(SystemExit, expected):
                        check()
                else:
                    check()
        errors = v3_control.local_preflight({ENTRY: raw}, entry_file=ENTRY, kind="prove", task_imports=list(allowed),
                                            verified_modules=set(), policy_doc={})
        if expected:
            self.assertRegex(" ".join(errors), expected)
        else:
            self.assertEqual(errors, [])

    def test_dependency_discovery_accepts_comments_but_raw_submission_guard_rejects_import_word(self):
        source = (
            "/- description /- nested -/ -/\nmodule\n-- section\n"
            "public import Mathlib.Data.Nat.Basic -- import graph\n"
            "import ResearchSupport.Defs\n\n-- import is a word in a comment\n" + THM
        )
        # Dependency discovery understands comments. CI scans the raw text at submission time.
        self.assertEqual(lean_guard.parse_import_header(source),
                         ([(4, "Mathlib.Data.Nat.Basic"), (5, "ResearchSupport.Defs")], []))
        self.check(source, expected=r"(?:line |:)4: .*import")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Sample.lean"
            path.write_text(source, encoding="utf-8")
            self.assertEqual(leck_preflight._parse_imports(path), ["Mathlib.Data.Nat.Basic", "ResearchSupport.Defs"])

    def test_raw_body_guard_distinguishes_commands_from_inline_cardinality(self):
        head = "import Mathlib\nopen Finset\n"
        for var in ("s", "T", "_x", "A1"):
            with self.subTest(var=var):
                example = f"example ({var} : Finset Nat) :\n    #{var} = {var}.card := rfl\n"
                self.check(head + example + THM, expected=r"(?:line |:)4: .*#")
        self.check(head + "example (s : Finset Nat) : Finset.card s = #s := rfl\n" + THM)
        self.check(head + "example (s : Finset Nat) :\n    #(s) = s.card := rfl\n" + THM)
        self.check("import Mathlib\ndef important := 1 -- imports, reimport, import_graph\n" + THM)

    def test_raw_body_guard_includes_comments_and_otherwise_valid_header_syntax(self):
        for line in ("-- dependency: import-graph", "/- import -/", "  import Mathlib", "import Mathlib -- note"):
            with self.subTest(line=line):
                self.check("import Mathlib\n" + line + "\n" + THM, expected=r"(?:line |:)2: .*import")
        self.check("module\n\npublic import Mathlib\n\n-- ordinary comment\n" + THM)
        self.check("import Mathlib\n" + THM + "-- import", expected=r"(?:line |:)3: .*import")

    def test_common_header_diagnostics_and_task_specific_grants(self):
        self.check(THM + "import Mathlib\n", expected="outside the file header")
        self.check("import Mathlib Data\n" + THM, expected="malformed import")
        self.check("import ResearchSupport.GRHSource.Part\n" + THM, expected="not allowed")
        self.check("import ResearchSupport.GRHSource.Part\n" + THM, allowed=["ResearchSupport.GRH"])
        specific = "import ResearchSupport.Numerics\n" + THM
        self.check(specific, expected="not allowed")
        self.check(specific, allowed=["ResearchSupport.Numerics"])
        self.check("/-\n" + THM + "-/\n", expected="theorem")

    def test_index_is_fetched_only_for_external_community_modules_once(self):
        client = Mock()
        client.fetch_verified_imports.return_value = {"Conjectures.Other.Example": "f" * 64}
        resolver = v3_control.VerifiedModules(client)
        task = "Conjectures.Other.Given"
        common = "import Mathlib\nimport " + task + "\n"
        archive_submit.validate_bundle({ENTRY: (common + THM).encode()}, ENTRY, task_imports=[task],
                                       verified_modules=resolver)
        client.fetch_verified_imports.assert_not_called()
        source = common + "import Conjectures.Other.Example\n" + THM
        archive_submit.validate_bundle({ENTRY: source.encode()}, ENTRY, task_imports=[task], verified_modules=resolver)
        with self.assertRaisesRegex(SystemExit, "not allowed"):
            archive_submit.validate_bundle({ENTRY: source.replace("Example", "Missing").encode()}, ENTRY,
                                           task_imports=[task], verified_modules=resolver)
        client.fetch_verified_imports.assert_called_once_with()

    def test_commented_statement_and_unassigned_entry_do_not_pass(self):
        raw = (THM + "-- False\n").encode()
        with self.assertRaisesRegex(SystemExit, "frozen statement"):
            archive_submit.validate_bundle({ENTRY: raw}, ENTRY, "False")

    def test_template_preserves_explicit_without_mathlib_flag_and_import_order(self):
        gap = {"module": MOD, "statement": "True", "imports": ["ResearchSupport.Defs", "ResearchSupport.Defs"],
               "proof_flags": ["without-mathlib"]}
        text = catalogue.template_text(gap, "prove")
        self.assertNotIn("import Mathlib", text)
        self.assertEqual(text.count("import ResearchSupport.Defs"), 1)
        self.assertEqual(catalogue.template_text({**gap, "proof_flags": [], "imports": ["Mathlib"]}, "prove")
                         .count("import Mathlib"), 1)
