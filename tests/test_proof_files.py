"""Proof paths from the terminal must yield exactly the bytes users intended."""

import io
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import archive_submit, proof_files, v3_control


ENTRY = "lean/Conjectures/Goldbach/Demo.lean"
MAIN = b"import Conjectures.Goldbach.Demo.Part\ntheorem Conjectures.Goldbach.Demo : True := trivial\n"
PART = ENTRY[:-5] + "/Part.lean"
HELPER = b"def n : Nat := 1\n"


class ProofReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Lean 目录 ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def archive(self, extension, pairs):
        path = self.root / ("proof" + extension)
        if extension == ".zip":
            with zipfile.ZipFile(path, "w") as fp:
                for name, content in pairs:
                    fp.writestr(name, content)
        else:
            with tarfile.open(path, "w:gz") as fp:
                for name, content in pairs:
                    member = tarfile.TarInfo(name)
                    member.size = len(content)
                    fp.addfile(member, io.BytesIO(content))
        return path

    def test_archive_uses_the_same_path_normalization_and_refuses_collisions(self):
        for ext in (".zip", ".tgz"):
            good = self.archive(ext, [("./" + ENTRY, MAIN), (PART, HELPER)])
            self.assertEqual(v3_control.collect_submission_files(good, ENTRY), {ENTRY: MAIN, PART: HELPER})
            for name in ("../" + ENTRY, "/" + ENTRY, "C:/" + ENTRY, "a/../" + ENTRY, "other.json"):
                with self.subTest(name=name), self.assertRaisesRegex(SystemExit, "Invalid|Unexpected file"):
                    proof_files.read_proof_source(self.archive(ext, [(name, MAIN)]))
            duplicate = self.archive(ext, [(ENTRY, MAIN), ("./" + ENTRY, HELPER)])
            with self.assertRaisesRegex(SystemExit, "Duplicate bundle path"):
                proof_files.read_proof_source(duplicate)
            duplicate.write_bytes(b"truncated")
            with self.assertRaisesRegex(SystemExit, "Cannot read proof source"):
                proof_files.read_proof_source(duplicate)

    def test_size_budget_applies_before_read_and_uses_selected_policy(self):
        src = self.archive(".zip", [(ENTRY, MAIN), (PART, HELPER)])
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError):
            with self.assertRaisesRegex(SystemExit, "Invalid size"):
                proof_files.read_proof_source(src, policy={"max_file_bytes": 1})
        for key, limit, message in (
            ("max_bundle_files", 1, "Too many"),
            ("max_bundle_bytes", len(MAIN), "Total uncompressed"),
            ("max_file_bytes", "not an integer", "server policy"),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(SystemExit, message):
                v3_control.collect_submission_files(src, ENTRY, policy={key: limit})
        self.assertEqual(proof_files.read_proof_source(src, names_only=True), {ENTRY: b"", PART: b""})
        self.assertEqual(proof_files.read_proof_source(src, policy={"max_file_bytes": len(MAIN)})[ENTRY], MAIN)

    def test_v3_directory_does_not_silently_overwrite_helpers_or_choose_between_entries(self):
        (self.root / "Demo.lean").write_bytes(MAIN)
        (self.root / "Part.lean").write_bytes(HELPER)
        (self.root / "Demo").mkdir()
        (self.root / "Demo/Part.lean").write_bytes(b"other\n")
        with self.assertRaisesRegex(SystemExit, "Duplicate bundle path"):
            v3_control.collect_submission_files(self.root, ENTRY)
        (self.root / ENTRY).parent.mkdir(parents=True)
        (self.root / ENTRY).write_bytes(MAIN)
        with self.assertRaisesRegex(SystemExit, "Ambiguous"):
            v3_control.collect_submission_files(self.root, ENTRY)
        (self.root / "Demo.lean").unlink()
        (self.root / PART).parent.mkdir()
        (self.root / PART).write_bytes(HELPER)
        self.assertEqual(v3_control.collect_submission_files(self.root, ENTRY), {ENTRY: MAIN, PART: HELPER})
        (self.root / "draft.txt").write_bytes(MAIN)
        with self.assertRaisesRegex(SystemExit, "Source must be"):
            v3_control.collect_submission_files(self.root / "draft.txt", ENTRY)

    def test_both_preflights_require_the_assigned_entry_and_valid_helper_paths(self):
        for files, message in (({PART: HELPER}, "entry file"),
                               ({ENTRY: MAIN, "Other.lean": HELPER}, "path|helper")):
            with self.subTest(message=message), self.assertRaisesRegex(SystemExit, message):
                archive_submit.validate_bundle(files, ENTRY)
            errors = v3_control.local_preflight(files, entry_file=ENTRY, kind="prove", task_imports=[],
                                                policy_doc={}, verified_modules=set())
            self.assertRegex(" ".join(errors), message)

    def test_validated_tar_bytes_can_be_kept_even_if_source_is_changed(self):
        src = self.archive(".tgz", [(ENTRY, MAIN), (PART, HELPER)])
        snapshot = src.read_bytes()
        src.write_bytes(b"changed after read")
        self.assertEqual(proof_files.read_proof_source(src, tar_bytes=snapshot), {ENTRY: MAIN, PART: HELPER})

    def test_rejects_case_colliding_files_and_directories_locally(self):
        part_upper = ENTRY[:-5] + "/DataPhiPart1.lean"
        part_lower = ENTRY[:-5] + "/DataphiPart1.lean"
        dir_upper = ENTRY[:-5] + "/SubDir/PartA.lean"
        dir_lower = ENTRY[:-5] + "/Subdir/PartB.lean"
        for ext in (".zip", ".tgz"):
            for pair in ((part_upper, part_lower), (dir_upper, dir_lower)):
                bad = self.archive(ext, [(ENTRY, MAIN), (pair[0], HELPER), (pair[1], HELPER)])
                with self.subTest(ext=ext, pair=pair), self.assertRaisesRegex(SystemExit, "Case-insensitive"):
                    proof_files.read_proof_source(bad)
        for pair in ((part_upper, part_lower), (dir_upper, dir_lower)):
            errs = v3_control.local_preflight(
                {ENTRY: MAIN, pair[0]: HELPER, pair[1]: HELPER},
                entry_file=ENTRY,
                kind="prove",
                task_imports=[],
                policy_doc={},
                verified_modules=set(),
            )
            self.assertTrue(any("case-insensitive" in e for e in errs), errs)
