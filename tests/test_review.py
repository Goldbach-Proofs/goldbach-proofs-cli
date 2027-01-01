"""Read-only review targeting, independent of where the CLI was installed."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from goldbach_cli import config, review, v3_control


TASK = {
    "id": "L-twin-primes-deep-example",
    "module": "Conjectures.Twins.Example",
    "file": "lean/Conjectures/Twins/Example.lean",
    "desk": "twin-primes",
}
SHA = "a" * 40


class ReviewTargets(unittest.TestCase):
    def test_nested_proof_checkout_is_used_for_reviews_and_desk_resolution(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(v3_control, "build_client") as remote,
            patch.object(review, "command", return_value=json.dumps([{"sha": SHA}])) as gh,
        ):
            root = Path(tmp)
            (root / ".git").touch()
            (root / "research").mkdir()
            (root / "lean").mkdir()
            (root / "research/gaps.json").write_text("[]", encoding="utf-8")
            (root / "research/problems.json").write_text(
                json.dumps({"bad": None, "twin-primes": {"gaps": [None, TASK]}}), encoding="utf-8-sig"
            )
            with patch.object(Path, "cwd", return_value=root / "lean"):
                self.assertEqual(config.infer_problem_for_gap(TASK["id"], None), "twin-primes")
                self.assertEqual(review.resolve_review_target(TASK["id"]), ("commit", SHA, TASK["file"]))
            remote.assert_not_called()
            gh.assert_called_once()
            query = parse_qs(urlsplit(gh.call_args.args[-1]).query)
            self.assertEqual(query, {"sha": ["main"], "per_page": ["1"], "path": [TASK["file"]]})

    def test_standalone_lookup_uses_exact_id_and_reads_only_tagged_published_reviews(self):
        with (
            patch.object(review, "workspace_gaps", return_value=()),
            patch.object(v3_control, "build_client") as remote,
            patch.object(review, "command") as gh,
            patch.object(review.subprocess, "run") as write,
            redirect_stdout(io.StringIO()) as out,
        ):
            remote.return_value.request.return_value = TASK
            gh.side_effect = map(json.dumps, (
                [{"sha": SHA}],
                [[{"body": "ordinary comment"}, {"body": "[agent-review] 有效评语", "user": {"login": "abc"}}]],
                [{"number": 42, "merge_commit_sha": SHA}],
                [[{"state": "DISMISSED", "body": "[agent-review] removed"}]],
            ))
            review.read_reviews(TASK["id"], 3)
            remote.return_value.request.assert_called_once_with("GET", "/api/v1/tasks/" + TASK["id"])
            write.assert_not_called()
            self.assertTrue(all(call.args[:2] == ("gh", "api") for call in gh.call_args_list))
            result = json.loads(out.getvalue())
            self.assertEqual(result["file"], TASK["file"])
            self.assertEqual(result["commit"], SHA)
            self.assertEqual([r["body"] for r in result["reviews"]], ["有效评语"])

    def test_module_limit_uses_recent_reviews_across_pr_and_commit(self):
        early, late = "2026-12-20T00:00:00Z", "2026-12-22T00:00:00Z"
        for pr_time, comment_time, expected in (
            (late, early, ["comment", "review"]),
            (early, late, ["review", "comment"]),
            (late, late, ["review", "comment"]),
            (late, None, ["comment", "review"]),
        ):
            with (
                self.subTest(pr_time=pr_time, comment_time=comment_time),
                patch.object(review, "resolve_review_target", return_value=("commit", SHA, TASK["file"])),
                patch.object(review, "fetch_associated_pr_reviews", return_value=[
                    {"body": "[agent-review] review", "submitted_at": pr_time},
                    {"body": "[agent-review] removed", "state": "DISMISSED", "submitted_at": late},
                ]),
                patch.object(review, "fetch_commit_comments", return_value=[
                    {"body": "[agent-review] comment", "created_at": comment_time},
                    {"body": "ordinary comment", "created_at": late},
                ]),
                redirect_stdout(io.StringIO()) as out,
            ):
                review.read_reviews(TASK["module"], 2)
                review.read_reviews(TASK["module"], 1)
                both, latest = (json.loads(line)["reviews"] for line in out.getvalue().splitlines())
                self.assertEqual([r["body"] for r in both], expected)
                self.assertEqual(latest, both[-1:])

    def test_wrong_task_or_unverified_path_never_reaches_github(self):
        with (
            patch.object(review, "workspace_gaps", return_value=()),
            patch.object(v3_control, "build_client") as remote,
            patch.object(review, "command") as gh,
        ):
            for altered in ({"id": "L-other"}, {"file": "README.md"}, {"module": "Conjectures.Other"}):
                remote.return_value.request.return_value = {**TASK, **altered}
                with self.subTest(altered=altered), self.assertRaisesRegex(SystemExit, "module name"):
                    review.resolve_review_target(TASK["id"])
            gh.assert_not_called()

    def test_review_preview_never_reads_or_posts_and_enforces_body_limits(self):
        with (
            patch.object(review, "resolve_review_target") as resolve,
            patch.object(review.subprocess, "run") as write,
            redirect_stdout(io.StringIO()) as out,
        ):
            review.review(TASK["id"], "  已检查   边界  ", "unknown", "codex", dry_run=True)
            self.assertEqual(out.getvalue().strip(), "[agent-review|codex] 已检查 边界")
            for invalid in ("", "🙂" * 51, "one\ntwo"):
                with self.assertRaises(ValueError):
                    review.review(TASK["id"], invalid, "unknown", "codex", dry_run=True)
            resolve.assert_not_called()
            write.assert_not_called()

    def test_same_authors_previous_review_blocks_a_second_post(self):
        with patch.object(review, "authenticated_login", return_value="Example"), patch.object(
            review, "fetch_commit_comments",
            return_value=[{"body": "[agent-review] checked", "user": {"login": "example"}}],
        ), patch.object(review.subprocess, "run") as write:
            with self.assertRaisesRegex(SystemExit, "already reviewed"):
                review.review(SHA, "second", "unknown", "codex")
            write.assert_not_called()

    def test_read_reviews_rejects_non_positive_or_bool_limit(self):
        for bad_limit in (0, -1, True, False):
            with self.subTest(bad_limit=bad_limit), self.assertRaisesRegex(ValueError, "positive"):
                review.read_reviews(SHA, bad_limit)
