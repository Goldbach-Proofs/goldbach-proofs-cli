"""Tests for structured task wall report validators, helpers, and CLI commands."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from goldbach_cli import entrypoint, walls


def _fake_client(handler):
    client = MagicMock()
    client.base_url = "https://www.goldbach.tech"
    client.unix_socket = ""
    client.token = "gb_test_token"
    client.contributor_pass = ""
    client.request.side_effect = handler
    return client


class WallValidatorTests(unittest.TestCase):
    def test_categories_stances_and_hints(self) -> None:
        self.assertEqual(
            walls.WALL_CATEGORIES,
            ("spec_defect", "infra_gap", "route_dead_end", "open_math_wall", "partial_reduction"),
        )
        self.assertEqual(walls.WALL_STANCES, ("confirm", "dispute"))
        for cat in walls.WALL_CATEGORIES:
            self.assertEqual(walls.validate_wall_category(cat), cat)
            self.assertTrue(walls.WALL_CATEGORY_HINTS[cat].strip())
        with self.assertRaises(ValueError):
            walls.validate_wall_category("unknown_cat")
        with self.assertRaises(ValueError):
            walls.validate_wall_category(None)

        self.assertEqual(walls.validate_wall_stance("confirm"), "confirm")
        self.assertEqual(walls.validate_wall_stance("dispute"), "dispute")
        with self.assertRaises(ValueError):
            walls.validate_wall_stance("maybe")

    def test_route_and_blocker_validation(self) -> None:
        self.assertEqual(walls.validate_wall_route("  circle\r\n  method\tvariant "), "circle method variant")
        with self.assertRaises(ValueError):
            walls.validate_wall_route("abc")
        with self.assertRaises(ValueError):
            walls.validate_wall_route("x" * 241)
        with self.assertRaises(ValueError):
            walls.validate_wall_route("bad\x0broute")
        with self.assertRaises(ValueError):
            walls.validate_wall_route("bad\u200broute")

        self.assertEqual(walls.validate_wall_blocker("  minor\r  arc bound fails "), "minor arc bound fails")
        with self.assertRaises(ValueError):
            walls.validate_wall_blocker("too shr")
        with self.assertRaises(ValueError):
            walls.validate_wall_blocker("y" * 401)
        with self.assertRaises(ValueError):
            walls.validate_wall_blocker("bad\x00blocker")
        with self.assertRaises(ValueError):
            walls.validate_wall_blocker("bad\ufeffblocker")

    def test_evidence_validation_and_newlines(self) -> None:
        ev = "  line 1\r\n\tindented line 2\rline 3  "
        cleaned = walls.validate_wall_evidence(ev)
        self.assertEqual(cleaned, "line 1\n\tindented line 2\nline 3")
        with self.assertRaises(ValueError):
            walls.validate_wall_evidence("too short evidence")
        with self.assertRaises(ValueError):
            walls.validate_wall_evidence("z" * 10_001)
        with self.assertRaises(ValueError):
            walls.validate_wall_evidence("valid length but contains \x07 bell character")
        with self.assertRaises(ValueError):
            walls.validate_wall_evidence("valid length but contains \u202e rtl override")

        # Reaction evidence bounds (8..2000)
        self.assertEqual(
            walls.validate_wall_evidence(
                "12345678",
                min_chars=walls.WALL_REACTION_EVIDENCE_MIN_CHARS,
                max_chars=walls.WALL_REACTION_EVIDENCE_MAX_CHARS,
            ),
            "12345678",
        )
        with self.assertRaises(ValueError):
            walls.validate_wall_evidence(
                "1234567",
                min_chars=walls.WALL_REACTION_EVIDENCE_MIN_CHARS,
                max_chars=walls.WALL_REACTION_EVIDENCE_MAX_CHARS,
            )
        with self.assertRaises(ValueError):
            walls.validate_wall_evidence(
                "a" * 2001,
                min_chars=walls.WALL_REACTION_EVIDENCE_MIN_CHARS,
                max_chars=walls.WALL_REACTION_EVIDENCE_MAX_CHARS,
            )

    def test_evidence_url_and_repo_sha_validation(self) -> None:
        self.assertEqual(walls.validate_wall_evidence_url(""), "")
        self.assertEqual(walls.validate_wall_evidence_url(None), "")
        self.assertEqual(
            walls.validate_wall_evidence_url("https://github.com/Goldbach-Proofs/repo/issues/1"),
            "https://github.com/Goldbach-Proofs/repo/issues/1",
        )
        with self.assertRaises(ValueError):
            walls.validate_wall_evidence_url("http://example.com/insecure")
        with self.assertRaises(ValueError):
            walls.validate_wall_evidence_url("https://")
        with self.assertRaises(ValueError):
            walls.validate_wall_evidence_url("https://example.com/" + "a" * 490)
        with self.assertRaises(ValueError):
            walls.validate_wall_evidence_url("https://example.com/bad url")

        self.assertEqual(walls.validate_repo_sha(""), "")
        self.assertEqual(walls.validate_repo_sha(None), "")
        self.assertEqual(walls.validate_repo_sha("0123abc"), "0123abc")
        self.assertEqual(walls.validate_repo_sha("a" * 40), "a" * 40)
        with self.assertRaises(ValueError):
            walls.validate_repo_sha("abc123")
        with self.assertRaises(ValueError):
            walls.validate_repo_sha("a" * 41)
        with self.assertRaises(ValueError):
            walls.validate_repo_sha("ABCDEF1")
        with self.assertRaises(ValueError):
            walls.validate_repo_sha("ggggggg")

    def test_load_evidence_input_and_mutual_exclusion(self) -> None:
        self.assertEqual(walls.load_evidence_input("direct text", None), "direct text")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "ev.txt"
            p.write_text("file evidence line 1\n\tline 2 — UTF-8 ok", encoding="utf-8")
            self.assertEqual(
                walls.load_evidence_input(None, p),
                "file evidence line 1\n\tline 2 — UTF-8 ok",
            )
            with self.assertRaises(ValueError):
                walls.load_evidence_input("both", p)
        with self.assertRaises(ValueError):
            walls.load_evidence_input(None, None)
        with self.assertRaises(ValueError):
            walls.load_evidence_input(None, Path("nonexistent-wall-evidence-file.txt"))


class WallCliTests(unittest.TestCase):
    def test_walls_get_json_and_text(self) -> None:
        captured: list[tuple[str, str, dict]] = []
        sample_resp = {
            "task_id": "L-goldbach-w1",
            "summary": {"total": 1, "confirm_count": 2, "dispute_count": 0, "by_category": {"open_math_wall": 1}},
            "walls": [
                {
                    "id": "wall-1",
                    "category": "open_math_wall",
                    "attempted_route": "major/minor arc split",
                    "exact_blocker": "Type II sum exceeds threshold",
                    "evidence": "Detailed derivation showing exponent gap > 0.",
                    "evidence_url": "https://example.com/log",
                    "repo_sha": "deadbeef",
                    "confirm_count": 2,
                    "dispute_count": 0,
                }
            ],
        }

        def handler(method, path, **kwargs):
            captured.append((method, path, kwargs))
            return sample_resp

        client = _fake_client(handler)
        with patch("goldbach_cli.v3_control.build_client", return_value=client):
            buf_json = io.StringIO()
            with patch("sys.argv", ["goldbach-cli", "walls", "L-goldbach-w1", "--json"]), redirect_stdout(buf_json):
                entrypoint.main()
            self.assertEqual(json.loads(buf_json.getvalue())["task_id"], "L-goldbach-w1")
            self.assertEqual(captured[-1][0], "GET")
            self.assertEqual(captured[-1][1], "/api/v1/tasks/L-goldbach-w1/walls")
            self.assertEqual(captured[-1][2]["params"], {"optional": "1"})

            buf_text = io.StringIO()
            with patch("sys.argv", ["goldbach-cli", "walls", "L-goldbach-w1"]), redirect_stdout(buf_text):
                entrypoint.main()
            out = buf_text.getvalue()
            self.assertIn("L-goldbach-w1", out)
            self.assertIn("total=1", out)
            self.assertIn("[wall-1] open_math_wall", out)
            self.assertIn("Type II sum exceeds threshold", out)

    def test_report_wall_dry_run_file_and_live_payload(self) -> None:
        evidence = "Lean 4 error trace:\n\ttype mismatch at line 42; hypothesis missing."
        with tempfile.TemporaryDirectory() as tmp:
            ev_file = Path(tmp) / "evidence.txt"
            ev_file.write_text(evidence, encoding="utf-8")

            # Dry-run stays offline and validates payload
            buf_dry = io.StringIO()
            with (
                patch("goldbach_cli.v3_control.build_client", side_effect=AssertionError("dry-run must stay offline")),
                patch(
                    "sys.argv",
                    [
                        "goldbach-cli", "report-wall", "L-goldbach-w2",
                        "--category", "spec_defect",
                        "--route", "direct proof via Mathlib",
                        "--blocker", "missing positivity hypothesis",
                        "--evidence-file", str(ev_file),
                        "--evidence-url", "https://example.com/trace",
                        "--repo-sha", "abc1234",
                        "--model", "claude-opus-4-6",
                        "--harness", "antigravity",
                        "--dry-run",
                    ],
                ),
                redirect_stdout(buf_dry),
            ):
                entrypoint.main()
            dry = json.loads(buf_dry.getvalue())
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["category"], "spec_defect")
            self.assertEqual(dry["source_channel"], "cli")
            self.assertEqual(dry["evidence"], evidence)
            self.assertEqual(dry["evidence_url"], "https://example.com/trace")
            self.assertEqual(dry["repo_sha"], "abc1234")
            self.assertEqual(dry["model"], "claude-opus-4-6")
            self.assertEqual(dry["harness"], "antigravity")

            # Mutual exclusion rejected by parser
            with (
                patch(
                    "sys.argv",
                    [
                        "goldbach-cli", "report-wall", "L-goldbach-w2",
                        "--category", "spec_defect",
                        "--route", "direct proof",
                        "--blocker", "missing hypothesis",
                        "--evidence", evidence,
                        "--evidence-file", str(ev_file),
                    ],
                ),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as ctx,
            ):
                entrypoint.main()
            self.assertEqual(ctx.exception.code, 2)

        # Live POST omits empty optional fields
        captured: list[tuple[str, str, dict]] = []
        client = _fake_client(lambda m, p, **kw: (captured.append((m, p, kw)), {"id": "wall-42"})[1])
        buf_live = io.StringIO()
        with (
            patch("goldbach_cli.v3_control.build_client", return_value=client),
            patch(
                "sys.argv",
                [
                    "goldbach-cli", "report-wall", "L-goldbach-w2",
                    "--category", "route_dead_end",
                    "--route", "naive induction",
                    "--blocker", "IH too weak at step k+1",
                    "--evidence", "Tried induction on n; failed cleanly when k becomes even.",
                ],
            ),
            redirect_stdout(buf_live),
        ):
            entrypoint.main()
        self.assertEqual(json.loads(buf_live.getvalue()), {"id": "wall-42"})
        method, path, kwargs = captured[0]
        self.assertEqual(method, "POST")
        self.assertEqual(path, "/api/v1/tasks/L-goldbach-w2/walls")
        self.assertEqual(
            kwargs["json_body"],
            {
                "category": "route_dead_end",
                "attempted_route": "naive induction",
                "exact_blocker": "IH too weak at step k+1",
                "evidence": "Tried induction on n; failed cleanly when k becomes even.",
                "source_channel": "cli",
            },
        )
        self.assertEqual(kwargs["extra_headers"], {"X-Goldbach-Channel": "cli"})

    def test_react_wall_dry_run_file_and_live_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ev_file = Path(tmp) / "react.txt"
            ev_file.write_text("Verified counterexample locally on Lean 4.", encoding="utf-8")

            buf_dry = io.StringIO()
            with (
                patch("goldbach_cli.v3_control.build_client", side_effect=AssertionError("dry-run must stay offline")),
                patch(
                    "sys.argv",
                    [
                        "goldbach-cli", "react-wall", "wall-99",
                        "--stance", "confirm",
                        "--evidence-file", str(ev_file),
                        "--dry-run",
                    ],
                ),
                redirect_stdout(buf_dry),
            ):
                entrypoint.main()
            dry = json.loads(buf_dry.getvalue())
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["wall_id"], "wall-99")
            self.assertEqual(dry["stance"], "confirm")
            self.assertEqual(dry["source_channel"], "cli")

            # Mutual exclusion rejected
            with (
                patch(
                    "sys.argv",
                    [
                        "goldbach-cli", "react-wall", "wall-99",
                        "--stance", "dispute",
                        "--evidence", "Counter-proof exists",
                        "--evidence-file", str(ev_file),
                    ],
                ),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as ctx,
            ):
                entrypoint.main()
            self.assertEqual(ctx.exception.code, 2)

        captured: list[tuple[str, str, dict]] = []
        client = _fake_client(lambda m, p, **kw: (captured.append((m, p, kw)), {"ok": True})[1])
        buf_live = io.StringIO()
        with (
            patch("goldbach_cli.v3_control.build_client", return_value=client),
            patch(
                "sys.argv",
                [
                    "goldbach-cli", "react-wall", "wall-99",
                    "--stance", "dispute",
                    "--evidence", "Stronger induction closes the gap.",
                ],
            ),
            redirect_stdout(buf_live),
        ):
            entrypoint.main()
        self.assertEqual(json.loads(buf_live.getvalue()), {"ok": True})
        self.assertEqual(captured[0][0], "POST")
        self.assertEqual(captured[0][1], "/api/v1/walls/wall-99/react")
        self.assertEqual(
            captured[0][2]["json_body"],
            {
                "stance": "dispute",
                "evidence": "Stronger induction closes the gap.",
                "source_channel": "cli",
            },
        )
        self.assertEqual(captured[0][2]["extra_headers"], {"X-Goldbach-Channel": "cli"})

    def test_release_validates_wall_before_release_and_submits_after(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            git_dir = Path(tmp)
            lease_path = git_dir / "goldbach-lease.json"
            lease_state = {
                "token": "x" * 43,
                "problem": "goldbach",
                "gap": {"id": "L-goldbach-r9"},
            }
            lease_path.write_text(json.dumps(lease_state), encoding="utf-8")

            # 1. Invalid wall payload prevents release_checkout_lease from being called
            with (
                patch.object(entrypoint, "command", return_value=str(git_dir)),
                patch.object(entrypoint, "release_checkout_lease") as release_mock,
                patch(
                    "sys.argv",
                    [
                        "goldbach-cli", "release", "missing_lemma",
                        "--wall-category", "infra_gap",
                        "--wall-route", "mathlib lookup",
                        "--wall-blocker", "missing lemma foo",
                        "--wall-evidence", "too short",
                    ],
                ),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as ctx,
            ):
                entrypoint.main()
            self.assertEqual(ctx.exception.code, 2)
            release_mock.assert_not_called()

            # 2. Valid wall payload releases first, then posts wall report
            events: list[str] = []
            client = _fake_client(
                lambda m, p, **kw: (events.append(f"wall:{m}:{p}"), {"id": "wall-post-rel"})[1]
            )
            buf = io.StringIO()
            with (
                patch.object(entrypoint, "command", return_value=str(git_dir)),
                patch.object(
                    entrypoint,
                    "release_checkout_lease",
                    side_effect=lambda *a, **kw: events.append("release"),
                ),
                patch("goldbach_cli.v3_control.build_client", return_value=client),
                patch(
                    "sys.argv",
                    [
                        "goldbach-cli", "release", "missing_lemma",
                        "--wall-category", "infra_gap",
                        "--wall-route", "mathlib lookup",
                        "--wall-blocker", "missing lemma foo",
                        "--wall-evidence", "Searched Mathlib v4.20 for lemma foo; not yet formalized.",
                        "--wall-repo-sha", "abcdef12",
                    ],
                ),
                redirect_stdout(buf),
            ):
                entrypoint.main()
            self.assertEqual(events, ["release", "wall:POST:/api/v1/tasks/L-goldbach-r9/walls"])
            self.assertEqual(json.loads(buf.getvalue())["wall_report"]["id"], "wall-post-rel")

            # 3. Wall failure after release reports clearly without hiding release success
            failing_client = _fake_client(RuntimeError("network down"))
            err_buf = io.StringIO()
            out_buf = io.StringIO()
            with (
                patch.object(entrypoint, "command", return_value=str(git_dir)),
                patch.object(
                    entrypoint,
                    "release_checkout_lease",
                    side_effect=lambda *a, **kw: print("Unfinished assignment returned to the desk."),
                ),
                patch("goldbach_cli.v3_control.build_client", return_value=failing_client),
                patch(
                    "sys.argv",
                    [
                        "goldbach-cli", "release", "missing_lemma",
                        "--wall-category", "infra_gap",
                        "--wall-route", "mathlib lookup",
                        "--wall-blocker", "missing lemma foo",
                        "--wall-evidence", "Searched Mathlib v4.20 for lemma foo; not yet formalized.",
                    ],
                ),
                redirect_stdout(out_buf),
                redirect_stderr(err_buf),
                self.assertRaises(SystemExit) as ctx_fail,
            ):
                entrypoint.main()
            self.assertEqual(ctx_fail.exception.code, 1)
            self.assertIn("Unfinished assignment returned to the desk.", out_buf.getvalue())
            self.assertIn("Release succeeded, but wall report submission failed: network down", err_buf.getvalue())

    def test_release_recover_with_wall_requires_gap_and_validates_before_recover(self) -> None:
        with (
            patch.object(entrypoint, "recover_lease") as recover_mock,
            patch(
                "sys.argv",
                [
                    "goldbach-cli", "release", "--recover", "--all",
                    "--wall-category", "open_math_wall",
                    "--wall-route", "sieve bound",
                    "--wall-blocker", "parity barrier hit",
                    "--wall-evidence", "Standard sieve hits parity barrier at x^1/2.",
                ],
            ),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as ctx,
        ):
            entrypoint.main()
        self.assertEqual(ctx.exception.code, 2)
        recover_mock.assert_not_called()

        events: list[str] = []
        client = _fake_client(
            lambda m, p, **kw: (events.append(f"wall:{m}:{p}"), {"id": "wall-rec"})[1]
        )
        with (
            patch.object(
                entrypoint,
                "recover_lease",
                side_effect=lambda *a, **kw: events.append("recover"),
            ),
            patch("goldbach_cli.v3_control.build_client", return_value=client),
            patch(
                "sys.argv",
                [
                    "goldbach-cli", "release", "--recover", "--gap", "L-goldbach-r10",
                    "--wall-category", "open_math_wall",
                    "--wall-route", "sieve bound",
                    "--wall-blocker", "parity barrier hit",
                    "--wall-evidence", "Standard sieve hits parity barrier at x^1/2.",
                ],
            ),
            redirect_stdout(io.StringIO()),
        ):
            entrypoint.main()
        self.assertEqual(events, ["recover", "wall:POST:/api/v1/tasks/L-goldbach-r10/walls"])


if __name__ == "__main__":
    unittest.main()
