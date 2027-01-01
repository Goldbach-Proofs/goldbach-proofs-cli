"""Offline regressions for checking a draft against several catalogue snapshots."""
from contextlib import redirect_stderr, redirect_stdout
import gzip
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import collision_check as check


class CollisionCorporaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name, data):
        path = self.root / ("private-" + name)
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        path.write_bytes(gzip.compress(raw) if name.endswith(".gz") else raw)
        return path

    def run_check(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = ["collision_check.py", *map(str, args)]
        with patch.object(sys, "argv", argv), redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = check.main()
            except SystemExit as exc:
                code = exc.code
        for text in (stdout.getvalue(), stderr.getvalue(), str(code)):
            self.assertNotIn("private-", text)
            self.assertNotIn(str(self.root), text)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_older_statement_is_checked_in_either_position(self):
        draft = {"id": "L-new", "statement": "∀ n : Nat, n + 0 = n"}
        old = dict(draft, id="L-reused", route_id="earlier")
        current = dict(old, statement="False", route_id="later")
        new = self.write("draft.json", {"tasks": [draft]})
        archive = self.write("old.json.gz", {old["id"]: old})
        recent = self.write("new.json", [current])
        self.assertEqual(self.run_check("--new", new, "--corpus", recent)[0], 0)
        for first, second in ((archive, recent), (recent, archive)):
            with self.subTest(archive_first=first == archive):
                code, out, err = self.run_check("--new", new, "--corpus", first, "--corpus", second)
                self.assertEqual((code, err), (1, ""))
                self.assertIn("Corpus 1 of 2", out)
                self.assertIn("Corpus 2 of 2", out)
                left, right = out.split("Corpus 2 of 2")
                past, present = (left, right) if first == archive else (right, left)
                self.assertIn("route=earlier", past)
                self.assertIn("max=1.000", past)
                self.assertNotIn("max=1.000", present)

    def test_top_is_per_snapshot_and_batch_pairs_are_reported_once(self):
        drafts = self.write("draft", [{"id": "L-a", "text": "abc"}, {"id": "L-b", "text": "abc"}])
        old = self.write("old", {"id": "L-a", "text": "abc", "route_id": "first"})
        recent = self.write("recent", {"id": "L-b", "text": "abc", "route_id": "last"})
        code, out, err = self.run_check("--new", drafts, "--top", 1, "--corpus", old, "--corpus", recent)
        self.assertEqual((code, err), (1, ""))
        for tid, route in (("L-a", "first"), ("L-b", "last")):
            self.assertIn("!! " + tid, out)
            self.assertIn("route=" + route, out)
        self.assertEqual(out.count("L-a <-> L-b"), 1)

    def test_id_only_or_batch_only_match_still_requests_review(self):
        old = self.write("old", {"id": "L-old", "statement": "True"})
        recent = self.write("recent", {"id": "L-recent", "statement": "False"})
        same_id = self.write("same-id", {"id": "L-old", "statement": "abc"})
        same_text = self.write("same-text", [{"id": "L-a", "text": "abc"}, {"id": "L-b", "text": "abc"}])
        for draft, hit in ((same_id, "!! L-old"), (same_text, "L-a <-> L-b")):
            code, out, err = self.run_check("--new", draft, "--corpus", old, "--corpus", recent)
            self.assertEqual((code, err), (1, ""))
            self.assertEqual(out.count(hit), 1)
            self.assertNotIn("max=1.000", out)

    def test_english_match_survives_unrelated_chinese_and_different_statement(self):
        fields = {"zh": "任意有限集", "en": "A sample theorem about primes"}
        new = self.write("draft", {"id": "L-new", "plain_statement": fields, "statement": "False"})
        old = self.write("old", {"id": "L-old", "plain_statement": dict(fields, zh="无穷多个素数"),
                                 "statement": "True"})
        recent = self.write("recent", {"id": "L-old", "text": "xyz"})
        code, out, err = self.run_check("--new", new, "--corpus", old, "--corpus", recent)
        self.assertEqual((code, err), (1, ""))
        self.assertIn("field=en, text=1.000", out)

    def test_sweep_separates_snapshots_and_reports_no_file_names(self):
        old = self.write("old", {"id": "L-old", "text": "Sidon set", "route_id": "r1"})
        recent = self.write("recent", {"id": "L-old", "text": "prime power", "route_id": "r2"})
        dest = self.root / "private-report.txt"
        code, out, err = self.run_check("--sweep-only", "--corpus", old, "--corpus", recent, "--out", dest)
        self.assertEqual((code, out, err), (0, "", ""))
        report = dest.read_text(encoding="utf-8")
        self.assertNotIn("private-", report)
        left, right = report.split("Corpus 2 of 2")
        self.assertIn("route=r1", left)
        self.assertIn("route=r2", right)
        self.assertNotIn("route=r2", left)
        self.assertNotIn("route=r1", right)
        self.assertNotIn("within-batch", report)

    def test_bad_snapshot_in_any_position_fails_before_output(self):
        row = {"id": "L-a", "statement": "True"}
        good = self.write("good", row)
        partial = self.write("partial", {"tasks": [row], "total": 2})
        duplicate = self.write("duplicate", [row, row])
        malformed = self.write("malformed", dict(row, plain_statement={"zh": "题", "en": ["text"]}))
        false_flag = self.write("false", dict(row, plain_statement={"zh": "题", "en": False}))
        truncated = self.write("broken.gz", row)
        truncated.write_bytes(truncated.read_bytes()[:-4])
        dest = self.root / "private-report.txt"
        for bad in (partial, duplicate, malformed, false_flag, truncated, self.root / "private-missing"):
            for first, second in ((bad, good), (good, bad)):
                with self.subTest(kind=bad.name, first_bad=first == bad):
                    code, out, err = self.run_check("--new", good, "--corpus", first, "--corpus", second,
                                                    "--out", dest)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn("Corpus 1" if first == bad else "Corpus 2", err)
                    self.assertFalse(dest.exists())

    def test_explicit_export_errors_in_a_later_wrapper_invalidate_the_report(self):
        row = {"id": "L-old", "statement": "True"}
        full = dict(tasks=[row], total=1, offset=0, has_more=False, next_offset=None,
                    returned=1, available=1, api_total=1, collected=1, complete=True,
                    shortfalls=[], summary=False, ok=True)
        good = self.write("complete", full)
        self.assertEqual(self.run_check("--sweep-only", "--corpus", good)[0], 0)
        for field, value in (
            ("complete", False), ("summary", True), ("shortfalls", ["private-note"]),
            ("ok", False), ("error", "private-failure"), ("has_more", True),
            ("offset", 1), ("next_offset", 1), ("total", True), ("total", 1.0),
            ("available", 0), ("returned", 0), ("collected", 0), ("api_total", 99),
        ):
            with self.subTest(field=field, value=value):
                bad = self.write("partial", {**full, field: value})
                code, out, err = self.run_check("--sweep-only", "--corpus", good, "--corpus", bad)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("Corpus 2", err)

    def test_empty_containers_cannot_hide_behind_another_valid_field(self):
        row = {"id": "L-old", "statement": "True", "plain_statement": {"en": "A theorem"}}
        good = self.write("legacy", {"id": "L-other", "plain_statement": None, "text": "abc"})
        self.assertEqual(self.run_check("--sweep-only", "--corpus", good)[0], 0)
        for field in ("statement", "plain_statement", "plain_zh", "plain_en", "text"):
            with self.subTest(field=field):
                bad = self.write("invalid", {**row, field: []})
                code, out, err = self.run_check("--new", good, "--corpus", bad, "--corpus", good)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("Corpus 1", err)

    def test_late_sweep_error_does_not_emit_and_existing_output_is_preserved(self):
        good = self.write("good", {"id": "L-a", "statement": "True"})
        bad = self.root / "private-duplicate-key.json"
        bad.write_bytes(b'{"private-key":1,"private-key":2}')
        code, out, err = self.run_check("--sweep-only", "--corpus", good, "--corpus", bad)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("Corpus 2", err)
        saved = good.read_bytes()
        code, out, _ = self.run_check("--sweep-only", "--corpus", good, "--out", good)
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(good.read_bytes(), saved)

    def test_clean_snapshots_and_single_file_compatibility(self):
        new = self.write("draft", {"id": "L-a", "statement": "True"})
        old = self.write("old", {"id": "L-b", "statement": "False"})
        code, one, err = self.run_check("--new", new, "--corpus", old)
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(one.startswith("=" * 78 + "\nCOLLISION CHECK   corpus=1  threshold=0.30\n"))
        self.assertNotIn("Corpus 1", one)
        code, two, err = self.run_check("--new", new, "--corpus", old, "--corpus", old)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(two.count("exact id collision: 0"), 2)
        self.assertEqual(two.count("within-batch"), 1)


if __name__ == "__main__":
    unittest.main()
