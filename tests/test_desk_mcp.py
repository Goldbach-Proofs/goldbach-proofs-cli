"""Tests for research desk CLI commands (`v3 desk ...`), launch helpers, and local stdio MCP server."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from goldbach_cli import desks, entrypoint, mcp_server, v3_control


def _sample_spec(**overrides):
    spec = {
        "slug": "collatz-lab",
        "title_zh": "考拉兹研究台",
        "title_en": "Collatz Research Desk",
        "question_zh": "每个正整数在 3n+1 迭代下是否最终到达 1？",
        "question_en": "Does every positive integer eventually reach 1 under the 3n+1 map?",
        "summary_zh": "围绕停时、密度界与局部轨道开展形式化协作。",
        "summary_en": "Collaborative Lean 4 formalization on stopping times and density bounds.",
        "formula": "T(n) = n/2 or 3n+1",
        "visibility": "reserve",
        "routes": [
            {
                "id": "stopping-time",
                "title_zh": "停时估计",
                "title_en": "Stopping Time Estimates",
                "description_zh": "几乎所有正整数的有限停时界。",
                "description_en": "Finite stopping-time bounds for almost all integers.",
            }
        ],
        "tasks": [
            {
                "id": "L-collatz-lab-base",
                "route_id": "stopping-time",
                "statement": "∀ n : Nat, n = n",
                "plain_statement": {"zh": "基础恒等式", "en": "Base identity"},
            }
        ],
    }
    spec.update(overrides)
    return spec


class DeskValidationAndCliTests(unittest.TestCase):
    def test_validate_desk_spec_local_accepts_valid_and_rejects_bad_slug_or_url(self) -> None:
        ok = desks.validate_desk_spec_local(_sample_spec())
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["normalized_desk"]["slug"], "collatz-lab")
        self.assertEqual(len(ok["routes"]), 1)
        self.assertEqual(len(ok["tasks"]), 1)

        bad_slug = desks.validate_desk_spec_local(_sample_spec(slug="goldbach"))
        self.assertFalse(bad_slug["ok"])
        self.assertTrue(any("slug" in e for e in bad_slug["errors"]))

        bad_cuts = desks.validate_desk_spec_local(_sample_spec(slug="cuts"))
        self.assertFalse(bad_cuts["ok"])
        self.assertTrue(any("slug" in e for e in bad_cuts["errors"]))

        bad_digits = desks.validate_desk_spec_local(_sample_spec(slug="collatz-3"))
        self.assertFalse(bad_digits["ok"])

        for bad_url in ("javascript:alert(1)", "http://", "https://"):
            bad_mat = desks.validate_desk_spec_local(
                _sample_spec(materials=[{"zh": "资料", "en": "Ref", "url": bad_url}])
            )
            self.assertFalse(bad_mat["ok"], f"expected failure for {bad_url!r}")
            self.assertTrue(any("materials[0].url" in e for e in bad_mat["errors"]))

        cyclic_routes = desks.validate_desk_spec_local(
            _sample_spec(
                routes=[
                    {"id": "r1", "title_zh": "一", "title_en": "One", "feeds": ["r2"]},
                    {"id": "r2", "title_zh": "二", "title_en": "Two", "feeds": ["r1"]},
                ],
                tasks=[],
            )
        )
        self.assertFalse(cyclic_routes["ok"])
        self.assertTrue(any("cycle" in e for e in cyclic_routes["errors"]))

        bad_task_prefix = desks.validate_desk_spec_local(
            _sample_spec(tasks=[{"id": "L-other-foo", "statement": "1 = 1"}])
        )
        self.assertFalse(bad_task_prefix["ok"])
        self.assertTrue(any("must start with 'L-collatz-lab-'" in e for e in bad_task_prefix["errors"]))

        # Task points_base validation
        good_pb = desks.validate_desk_spec_local(
            _sample_spec(tasks=[{"id": "L-collatz-lab-base", "route_id": "stopping-time", "statement": "1 = 1", "points_base": 250}])
        )
        self.assertTrue(good_pb["ok"], good_pb)
        for bad_pb in (0, -1, 100_001, True, "50"):
            bad_pb_res = desks.validate_desk_spec_local(
                _sample_spec(tasks=[{"id": "L-collatz-lab-base", "route_id": "stopping-time", "statement": "1 = 1", "points_base": bad_pb}])
            )
            self.assertFalse(bad_pb_res["ok"], f"expected failure for points_base={bad_pb!r}")
            self.assertTrue(any("points_base" in e for e in bad_pb_res["errors"]))

    def test_v3_desk_create_dry_run_and_launch_from_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            spec_path = Path(tmp) / "desk.json"
            spec_path.write_text(json.dumps(_sample_spec(), ensure_ascii=False), encoding="utf-8")

            fake_client = MagicMock()
            fake_client.base_url = "https://www.goldbach.tech"
            fake_client.unix_socket = ""
            fake_client.request.side_effect = [
                {"dry_run": True, "ok": True, "desk": {"slug": "collatz-lab"}},
            ]
            buf = io.StringIO()
            with (
                patch("goldbach_cli.v3_control.build_client", return_value=fake_client),
                patch(
                    "sys.argv",
                    ["goldbach_cli.py", "v3", "desk", "create", "--file", str(spec_path), "--dry-run"],
                ),
                redirect_stdout(buf),
            ):
                entrypoint.main()

            out = json.loads(buf.getvalue())
            self.assertTrue(out["ok"])
            self.assertTrue(out["dry_run"])
            self.assertEqual(out["tasks_local_validated"], 1)
            fake_client.request.assert_called_once()
            args, kwargs = fake_client.request.call_args
            self.assertEqual(args, ("POST", "/api/v1/desks"))
            self.assertEqual(kwargs["params"], {"dry_run": "1"})
            self.assertEqual(kwargs["json_body"]["slug"], "collatz-lab")

    def test_v3_desk_list_show_update_visibility_and_verify(self) -> None:
        fake_client = MagicMock()
        fake_client.base_url = "https://www.goldbach.tech"
        fake_client.unix_socket = ""
        fake_client.request.return_value = {"desks": [{"slug": "collatz-lab", "visibility": "public", "origin": "dynamic", "title_zh": "考拉兹"}]}
        with patch("goldbach_cli.v3_control.build_client", return_value=fake_client):
            buf = io.StringIO()
            with redirect_stdout(buf):
                v3_control.main(["desk", "list", "--visibility", "all", "--json"])
            self.assertEqual(json.loads(buf.getvalue())["desks"][0]["slug"], "collatz-lab")

            fake_client.request.return_value = {"slug": "collatz-lab", "visibility": "public"}
            with redirect_stdout(io.StringIO()):
                v3_control.main(["desk", "update", "collatz-lab", "--formula", "3n+1", "--title-en", "Collatz"])
            fake_client.request.assert_called_with(
                "PATCH",
                "/api/v1/desks/collatz-lab",
                json_body={"title_en": "Collatz", "formula": "3n+1"},
            )

            with redirect_stdout(io.StringIO()):
                v3_control.main(["desk", "visibility", "collatz-lab", "--visibility", "public", "--reason", "launch"])
            fake_client.request.assert_called_with(
                "POST",
                "/api/v1/desks/collatz-lab/visibility",
                json_body={"visibility": "public", "reason": "launch"},
            )

            fake_client.request.return_value = {"status": "checking", "job_id": "job_pts"}
            with redirect_stdout(io.StringIO()):
                v3_control.main([
                    "task", "add",
                    "--desk", "collatz-lab",
                    "--id", "L-collatz-lab-bounty",
                    "--statement", "∀ n : Nat, n = n",
                    "--points-base", "120",
                ])
            _, kwargs = fake_client.request.call_args
            self.assertEqual(kwargs["json_body"]["points_base"], 120)

            fake_client.request.return_value = {"id": "L-collatz-lab-bounty", "points_base": 300}
            with redirect_stdout(io.StringIO()):
                v3_control.main(["task", "update", "L-collatz-lab-bounty", "--points-base", "300"])
            fake_client.request.assert_called_with(
                "PATCH",
                "/api/v1/tasks/L-collatz-lab-bounty",
                json_body={"points_base": 300},
            )


class DeskOutcomesTests(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.client.base_url = "https://example.invalid"
        self.desk = {"slug": "collatz-lab", "visibility": "reserve"}
        self.receipt = {"status": "checking", "job_id": "job_demo"}

    def test_desk_preview_local_only_requires_no_login_or_network(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(v3_control, "build_client", side_effect=AssertionError):
            path = Path(tmp) / "新研究台.json"
            path.write_text(json.dumps(_sample_spec()), encoding="utf-8-sig")
            stream = io.StringIO()
            with redirect_stdout(stream):
                v3_control.main(["desk", "launch", "--file", str(path), "--local-only"])
            self.assertTrue(json.loads(stream.getvalue())["local_only"])

    def test_checking_reserve_desk_is_neither_public_nor_published(self):
        self.client.request.side_effect = [self.desk, self.receipt]
        res = desks.launch_desk_bundle(self.client, _sample_spec(), verify_live=True)
        self.assertEqual(res["stage"], "tasks_checking")
        self.assertNotIn("public_url", res)
        self.assertFalse(res["tasks_published"])
        self.assertEqual(res["next_step"], "gb job job_demo --wait")
        self.assertEqual(self.client.request.call_count, 2)

    def test_verdict_matters_even_when_the_job_completed(self):
        for state, verdict, expected in (("completed", "accepted", True), ("completed", "rejected", False),
                                         ("failed", "error", False), ("cancelled", "accepted", False)):
            with self.subTest(state=state, verdict=verdict):
                self.client.request.side_effect = [
                    self.desk, self.receipt, {"state": "running"},
                    {"state": state, "result": {"verdict": verdict}},
                ]
                res = desks.launch_desk_bundle(self.client, _sample_spec(), wait_tasks=True, poll_interval=0)
                self.assertTrue(res["desk_created"])
                self.assertEqual(res["ok"], expected)
                self.assertEqual(res["tasks_published"], expected)
                self.assertEqual(res["tasks_job"]["state"], state)
                self.assertEqual(res["tasks_submission"]["job_id"], "job_demo")

    def test_partial_publication_failure_keeps_desk_and_does_not_replay(self):
        self.client.request.side_effect = [self.desk, v3_control.ApiError(409, "duplicate_task", "already exists")]
        res = desks.launch_desk_bundle(self.client, _sample_spec())
        self.assertFalse(res["ok"])
        self.assertTrue(res["desk_created"])
        self.assertEqual(res["desk"], self.desk)
        self.assertEqual(res["code"], "duplicate_task")
        self.assertIn("gb desk show", res["next_step"])
        self.assertEqual(self.client.request.call_count, 2)

    def test_job_resume_only_reads_the_existing_id_and_signals_rejection(self):
        self.client.request.return_value = {"state": "completed", "result": {"verdict": "rejected"}}
        with (
            patch.object(v3_control, "build_client", return_value=self.client),
            redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as exit_code,
        ):
            v3_control.main(["job", "job_demo", "--wait"])
        self.assertEqual(exit_code.exception.code, 2)
        self.client.request.assert_called_once_with("GET", "/api/v1/jobs/job_demo")

    def test_verifier_requires_the_right_page_and_valid_tasks(self):
        self.client.request.return_value = {**self.desk, "visibility": "public",
                                            "title_zh": "测试", "title_en": "Math & Test"}
        responses = [(200, "text/html", b"site.css wrong page"),
                     (200, "text/html", b"site.css Math &amp; Test"),
                     (200, "application/json", b"<html>sorry</html>"),
                     (200, "application/json", b'{"tasks":[{"desk":"wrong"}]}')]
        with patch.object(desks, "_http_probe", side_effect=responses):
            res = desks.verify_desk_live(self.client, "collatz-lab")
        self.assertFalse(res["ok"])
        self.assertTrue(res["checks"]["page_en"]["ok"])
        self.assertFalse(res["checks"]["page_zh"]["ok"])
        self.assertFalse(res["checks"]["api_overview"]["ok"])
        self.assertFalse(res["checks"]["api_tasks"]["ok"])

    def test_mismatched_task_desk_fails_before_writes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(v3_control, "build_client", return_value=self.client):
            path = Path(tmp) / "tasks.json"
            path.write_text(json.dumps({"desk": "test", "tasks": [{}]}), encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "different desk"):
                v3_control.main(["task", "add", "--desk", "other", "--file", str(path)])
            self.client.request.assert_not_called()


class PublicationParityTests(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.server = mcp_server.GoldbachMcpServer(self.client)
        self.task = _sample_spec()["tasks"][0]
        self.ident = self.task["id"]
        self.path = f"/api/v1/tasks/{self.ident}"

    def test_visibility_defaults_to_reserve_unless_explicitly_public(self):
        spec = _sample_spec()
        spec.pop("tasks")
        spec.pop("visibility")
        self.assertEqual(desks.validate_desk_spec_local(spec)["normalized_desk"]["visibility"], "reserve")
        for visibility in ("reserve", "public"):
            data = spec if visibility == "reserve" else {**spec, "visibility": "public"}
            for tool in ("goldbach_create_desk", "goldbach_launch_desk_bundle"):
                self.client.request.return_value = {"slug": "collatz-lab", "visibility": visibility}
                if tool == "goldbach_launch_desk_bundle":
                    data = {**data, "verify_live": False}
                error, result = self.server.call_tool(tool, data)
                self.assertFalse(error, result)
                self.assertEqual(self.client.request.call_args.kwargs["json_body"]["visibility"], visibility)

    def test_mixed_modes_never_silently_ignore_task_fields(self):
        with patch.object(v3_control, "build_client", return_value=self.client), tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "batch.json"
            path.write_text(json.dumps({"desk": "collatz-lab", "tasks": [self.task]}), encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "--file"):
                v3_control.main(["task", "add", "--file", str(path), "--statement", "False"])
            path.write_text(json.dumps({"dry_run": True, "tasks": [self.task]}), encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "--dry-run"):
                v3_control.main(["desk", "launch", "--tasks-file", str(path)])
            self.client.request.assert_not_called()

    def test_desk_invalid_or_unconfirmed_preview_is_not_success(self):
        spec = _sample_spec()
        spec.pop("tasks")
        self.client.request.return_value = {"slug": "collatz-lab", "visibility": "public"}
        for tool, args in (("goldbach_validate_desk_spec", spec), ("goldbach_create_desk", spec),
                           ("goldbach_create_desk", {**spec, "dry_run": True})):
            error, result = self.server.call_tool(tool, args)
            self.assertTrue(error, result)
            self.assertEqual(result["error"], "invalid_receipt")
        self.assertFalse(desks.validate_desk_spec_local({**spec, "dry_run": True})["ok"])

    def test_mcp_rejects_missing_nested_fields_and_ambiguous_write_controls(self):
        for item in ({}, {"id": self.ident}, {**self.task, "statement": " "}, {**self.task, "desk": "wrong"},
                     {**self.task, "dry_run": True}, {**self.task, "id": "L-other-case"}):
            error, result = self.server.call_tool("goldbach_publish_tasks", {"desk": "collatz-lab", "tasks": [item]})
            self.assertTrue(error, result)
            self.assertEqual(result["error"], "invalid_arguments")
        self.client.request.assert_not_called()

    def test_only_confirmed_receipts_report_task_preview_or_publication(self):
        args = {"desk": "collatz-lab", "tasks": [self.task]}
        preview = {"ok": True, "dry_run": True, "validated": 1}
        published = {"status": "published", "tasks": [{"id": self.ident}]}
        for dry, response, success in (
            (True, preview, True), (True, published, False), (True, {**preview, "validated": 0}, False),
            (False, preview, False), (False, published, True), (False, {"status": "checking"}, False),
            (False, {"status": "checking", "job_id": "job_demo"}, True),
            (False, {"status": "published", "tasks": [{"id": "L-other"}]}, False),
        ):
            self.client.request.return_value = response
            error, result = self.server.call_tool("goldbach_publish_tasks", {**args, "dry_run": dry})
            self.assertEqual(not error, success, result)
            if not success:
                self.assertEqual(result["error"], "invalid_receipt")

    def test_challenge_inline_and_file_cannot_silently_override_each_other(self):
        self.client.request.return_value = {"ok": True, "dry_run": True, "validated": 1}
        with patch.object(v3_control, "build_client", return_value=self.client), redirect_stdout(io.StringIO()):
            inline = ["task", "add", "--desk", "collatz-lab", "--id", self.ident, "--statement", "True",
                      "--dry-run"]
            v3_control.main(inline + ["--role", "target", "--challenge-only"])
            body = self.client.request.call_args.kwargs["json_body"]
            self.assertIs(body["challenge_only"], True)
            self.assertEqual(body["role"], "target")
            v3_control.main(inline)
            self.assertNotIn("challenge_only", self.client.request.call_args.kwargs["json_body"])
            with self.assertRaisesRegex(SystemExit, "--file"):
                v3_control.main(["task", "add", "--file", "tasks.json", "--challenge-only"])

    def test_challenge_update_is_explicit_and_independent_of_role(self):
        with patch.object(v3_control, "build_client", return_value=self.client), redirect_stdout(io.StringIO()):
            for flag, enabled in (("--challenge-only", True), ("--no-challenge-only", False)):
                self.client.request.return_value = {"id": self.ident, "challenge_only": enabled}
                v3_control.main(["task", "update", self.ident, flag])
                self.client.request.assert_called_with("PATCH", self.path, json_body={"challenge_only": enabled})
                self.assertIs(self.client.request.call_args.kwargs["json_body"]["challenge_only"], enabled)
            v3_control.main(["task", "update", self.ident, "--role", "target"])
            self.client.request.assert_called_with("PATCH", self.path, json_body={"role": "target"})

    def test_challenge_mcp_boolean_only_on_both_write_paths(self):
        for value in (True, False, 0, 1, "false", None):
            for tool, args, response in (
                ("goldbach_publish_tasks",
                 {"desk": "collatz-lab", "tasks": [{**self.task, "challenge_only": value}], "dry_run": True},
                 {"ok": True, "dry_run": True, "validated": 1}),
                ("goldbach_update_task", {"task_id": self.ident, "challenge_only": value},
                 {"id": self.ident, "challenge_only": value}),
            ):
                with self.subTest(tool=tool, value=value):
                    self.client.request.reset_mock()
                    self.client.request.return_value = response
                    error, result = self.server.call_tool(tool, args)
                    if type(value) is not bool:
                        self.assertTrue(error)
                        self.assertIn("challenge_only", result["message"])
                        self.client.request.assert_not_called()
                    else:
                        self.assertFalse(error, result)
                        body = self.client.request.call_args.kwargs["json_body"]
                        item = body["tasks"][0] if tool == "goldbach_publish_tasks" else body
                        self.assertIs(item["challenge_only"], value)

    def test_challenge_file_checks_metadata_before_sending(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(v3_control, "build_client", return_value=self.client):
            path = Path(tmp) / "batch.json"
            for fields in ({"challenge_only": "true"}, {"challenge_only": 0}, {"challenge_only": None},
                           {"metadata": {"challenge_only": 1}},
                           {"challenge_only": False, "metadata": {"challenge_only": True}}):
                path.write_text(json.dumps({"desk": "collatz-lab", "tasks": [{**self.task, **fields}]}))
                with self.subTest(fields=fields), redirect_stderr(io.StringIO()) as err:
                    with self.assertRaises(SystemExit):
                        v3_control.main(["task", "add", "--file", str(path), "--dry-run"])
                    self.assertIn("challenge_only", err.getvalue())
                    self.client.request.assert_not_called()

    def test_cli_and_mcp_preserve_omitted_language_with_one_read(self):
        current = {"id": self.ident, "brief": {"zh": "旧", "en": "old"},
                   "plain_statement": {"zh": "命题", "en": "previous"}}
        self.client.request.side_effect = [current, {"id": self.ident}] * 2
        with patch.object(v3_control, "build_client", return_value=self.client), redirect_stdout(io.StringIO()):
            v3_control.main(["task", "update", self.ident, "--brief-zh", "新"])
        self.client.request.assert_called_with("PATCH", self.path, json_body={"brief": {"zh": "新", "en": "old"}})
        args = {"task_id": self.ident, "brief": {"zh": "新"}, "plain_statement": {"en": "new statement"}}
        error, result = self.server.call_tool("goldbach_update_task", args)
        self.assertFalse(error, result)
        self.client.request.assert_called_with(
            "PATCH", self.path, json_body={"brief": {"zh": "新", "en": "old"},
                                          "plain_statement": {"zh": "命题", "en": "new statement"}}
        )
        self.assertEqual(self.client.request.call_count, 4)
        self.assertEqual(args["brief"], {"zh": "新"})

    def test_no_empty_or_unverifiable_updates(self):
        with patch.object(v3_control, "build_client", return_value=self.client), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                v3_control.main(["task", "update", self.ident])
        for tool, args in (("goldbach_update_task", {"task_id": self.ident, "brief": {}}),
                           ("goldbach_update_desk", {"slug": "collatz-lab"})):
            error, _ = self.server.call_tool(tool, args)
            self.assertTrue(error)
        self.client.request.assert_not_called()
        self.client.request.return_value = {"id": "L-wrong", "brief": {}}
        error, _ = self.server.call_tool("goldbach_update_task", {"task_id": self.ident, "brief": {"zh": "新"}})
        self.assertTrue(error)
        self.client.request.assert_called_once_with("GET", self.path)


class McpServerTests(unittest.TestCase):
    def test_input_schema_drives_dispatch_before_writes(self):
        client = MagicMock()
        server = mcp_server.GoldbachMcpServer(client)
        examples = [
            ("goldbach_publish_tasks", {"desk": "test", "tasks": [{}], "dryRun": True}),
            ("goldbach_publish_tasks", {"desk": "test", "tasks": [{}], "dry_run": "false"}),
            ("goldbach_publish_tasks", {"desk": "test", "tasks": ["wrong type"]}),
            ("goldbach_update_task", {"task_id": "L-x", "points_base": True}),
            ("goldbach_launch_desk_bundle", _sample_spec(skip_lean_check=1)),
            ("goldbach_create_desk", _sample_spec()),
            ("goldbach_set_desk_visibility", {"slug": "test", "visibility": "typo"}),
            ("goldbach_set_desk_visibility", {"visibility": "public"}),
            ("goldbach_update_desk", []),
        ]
        for name, args in examples:
            with self.subTest(name=name, args=args):
                failed, err = server.call_tool(name, args)
                self.assertTrue(failed)
                self.assertEqual(err["error"], "invalid_arguments")
                if name == "goldbach_create_desk":
                    self.assertIn("goldbach_launch_desk_bundle", err["message"])
        client.request.assert_not_called()

    def test_unacknowledgeable_calls_never_write(self):
        client = MagicMock()
        server = mcp_server.GoldbachMcpServer(client)
        msg = {"jsonrpc": "2.0", "method": "tools/call", "params": {
            "name": "goldbach_set_desk_visibility", "arguments": {"slug": "sample", "visibility": "public"},
        }}
        self.assertIsNone(server.handle_message(msg))
        self.assertIn("error", server.handle_message({**msg, "id": 1, "jsonrpc": "1.0"}))
        self.assertIn("error", server.handle_message({**msg, "id": 2, "params": "broken"}))
        client.request.assert_not_called()

    def test_all_tools_disclose_read_only_status_and_newer_protocol(self):
        server = mcp_server.GoldbachMcpServer(MagicMock())
        message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}
        self.assertEqual(server.handle_message(message)["result"]["protocolVersion"], "2025-11-25")
        hints = {t["name"]: t["annotations"]["readOnlyHint"] for t in mcp_server.TOOLS}
        self.assertEqual(len(hints), len(mcp_server.TOOLS))
        self.assertTrue(hints["goldbach_validate_desk_spec"])
        self.assertFalse(hints["goldbach_launch_desk_bundle"])
        self.assertFalse(hints["goldbach_submit_task_exchange"])

    def _run_stdio(self, server: mcp_server.GoldbachMcpServer, messages: list[dict]) -> list[dict]:
        raw_in = "\n".join(json.dumps(m) for m in messages) + "\n"
        out = io.StringIO()
        server.serve_stdio(io.StringIO(raw_in), out)
        return [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]

    def test_mcp_initialize_tools_list_whoami_and_launch_bundle(self) -> None:
        fake_client = MagicMock()
        fake_client.base_url = "https://www.goldbach.tech"
        fake_client.unix_socket = ""

        def fake_request(method, path, **kwargs):
            if method == "GET" and path == "/api/v1/whoami":
                return {"handle": "alice", "scopes": ["publish"]}
            if method == "POST" and path == "/api/v1/desks":
                return {
                    "slug": kwargs["json_body"]["slug"],
                    "visibility": kwargs["json_body"]["visibility"],
                    "title_zh": kwargs["json_body"]["title_zh"],
                    "title_en": kwargs["json_body"]["title_en"],
                    "routes": kwargs["json_body"].get("routes") or [],
                }
            if method == "POST" and path == "/api/v1/tasks":
                return {"status": "checking", "job_id": "job_123"}
            if method == "POST" and path == "/api/v1/desks/collatz-lab/visibility":
                return {"slug": "collatz-lab", "visibility": kwargs["json_body"]["visibility"]}
            if method == "GET" and path == "/api/v1/desks/collatz-lab":
                return {
                    "slug": "collatz-lab",
                    "visibility": "public",
                    "title_zh": "考拉兹研究台",
                    "title_en": "Collatz Research Desk",
                    "routes": [{"id": "stopping-time"}],
                }
            raise AssertionError(f"Unexpected call: {method} {path} {kwargs}")

        fake_client.request.side_effect = fake_request
        server = mcp_server.GoldbachMcpServer(fake_client)

        responses = self._run_stdio(
            server,
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "goldbach_whoami", "arguments": {}}},
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "goldbach_launch_desk_bundle",
                        "arguments": {**_sample_spec(), "verify_live": False},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "goldbach_set_desk_visibility",
                        "arguments": {"slug": "collatz-lab", "visibility": "public", "reason": "go live"},
                    },
                },
            ],
        )

        # Notification must not emit a response -> 5 responses for ids 1..5
        self.assertEqual([r["id"] for r in responses], [1, 2, 3, 4, 5])
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "goldbach-desk-mcp")
        tool_names = {t["name"] for t in responses[1]["result"]["tools"]}
        self.assertIn("goldbach_create_desk", tool_names)
        self.assertIn("goldbach_launch_desk_bundle", tool_names)
        self.assertIn("goldbach_verify_desk_live", tool_names)

        whoami_res = responses[2]["result"]
        self.assertFalse(whoami_res["isError"])
        self.assertTrue(whoami_res["structuredContent"]["can_launch_desk"])
        self.assertFalse(whoami_res["structuredContent"]["is_admin"])

        launch_res = responses[3]["result"]
        self.assertFalse(launch_res["isError"])
        self.assertTrue(launch_res["structuredContent"]["ok"])
        self.assertEqual(launch_res["structuredContent"]["tasks_submission"]["job_id"], "job_123")

        vis_res = responses[4]["result"]
        self.assertFalse(vis_res["isError"])
        self.assertEqual(vis_res["structuredContent"]["visibility"], "public")

        # Verify live probe tool with mocked HTTP probes
        def fake_probe(_client, path, timeout=20.0):
            if "lang=zh" in path:
                return 200, "text/html; charset=utf-8", '<link href="../../site.css"><h1>考拉兹研究台</h1>'.encode("utf-8")
            if "lang=en" in path:
                return 200, "text/html; charset=utf-8", b'<link href="../../site.css"><h1>Collatz Research Desk</h1>'
            return 200, "application/json", b'{"tasks":[]}'

        with patch("goldbach_cli.desks._http_probe", side_effect=fake_probe):
            is_err, payload = server.call_tool("goldbach_verify_desk_live", {"slug": "collatz-lab"})
        self.assertFalse(is_err)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["checks"]["page_zh"]["title_present"])
        self.assertTrue(payload["checks"]["page_en"]["title_present"])

    def test_mcp_returns_structured_error_on_api_forbidden(self) -> None:
        fake_client = MagicMock()
        fake_client.base_url = "https://www.goldbach.tech"
        fake_client.unix_socket = ""
        fake_client.request.side_effect = v3_control.ApiError(403, "forbidden", "token lacks required scope 'publish'")
        server = mcp_server.GoldbachMcpServer(fake_client)
        spec = _sample_spec()
        spec.pop("tasks")
        is_err, payload = server.call_tool("goldbach_create_desk", spec)
        self.assertTrue(is_err)
        self.assertEqual(payload["status"], 403)
        self.assertEqual(payload["error"], "forbidden")

    def test_mcp_hard_flag_tools_and_cli_commands(self) -> None:
        fake_client = MagicMock()
        fake_client.base_url = "https://www.goldbach.tech"
        fake_client.unix_socket = ""

        def fake_request(method, path, **kwargs):
            if method == "GET" and path == "/api/v1/whoami":
                return {"handle": "pub-alice", "scopes": ["publish"]}
            if method == "POST" and path == "/api/v1/tasks/L-goldbach-hard-1/hard-flag":
                return {
                    "flag_id": 7,
                    "task_id": "L-goldbach-hard-1",
                    "desk": "goldbach",
                    "hard_flag": {
                        "flag_id": 7,
                        "status": "pending_review",
                        "pending_review": True,
                        "reason_short": kwargs["json_body"]["reason_short"],
                        "flagged_by": "pub-alice",
                        "model": kwargs["json_body"]["model"],
                    },
                }
            if method == "GET" and path == "/api/v1/hard-flags":
                return {
                    "total": 1,
                    "flags": [
                        {
                            "flag_id": 7,
                            "task_id": "L-goldbach-hard-1",
                            "status": "pending_review",
                            "reason_short": "依赖未证广义黎曼猜想",
                            "flagged_by": "bob",
                            "model": "claude-opus-4-6",
                        }
                    ],
                }
            if method == "GET" and path == "/api/v1/hard-flags/7":
                return {"flag_id": 7, "task_id": "L-goldbach-hard-1", "evidence": "Detailed blocker"}
            if method == "POST" and path == "/api/v1/hard-flags/7/review":
                dec = kwargs["json_body"]["decision"]
                return {
                    "decision": dec,
                    "points_awarded": 15 if dec == "approve" else 0,
                    "permission_revoked": dec == "reject",
                }
            if method == "GET" and path == "/api/v1/admin/hard-flag-permissions":
                return {"permissions": [{"handle": "bob", "can_flag": False}]}
            if method == "POST" and path == "/api/v1/admin/hard-flag-permissions/bob/restore":
                return {"restored": True, "target": "bob"}
            if method == "GET" and path == "/api/v1/tasks":
                return {
                    "total": 1,
                    "tasks": [
                        {
                            "id": "L-goldbach-hard-1",
                            "desk": "goldbach",
                            "points": 20,
                            "readiness": "ready",
                            "plain_statement": {"zh": "测试命题"},
                            "hard_flag": {
                                "pending_review": True,
                                "reason_short": "依赖未证GRH",
                                "flagged_by": "bob",
                                "model": "claude-opus-4-6",
                            },
                        }
                    ],
                }
            raise AssertionError(f"Unexpected call: {method} {path} {kwargs}")

        fake_client.request.side_effect = fake_request
        server = mcp_server.GoldbachMcpServer(fake_client)

        # Tool discovery & whoami capability flag
        list_resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertTrue(
            {
                "goldbach_list_hard_flags",
                "goldbach_get_hard_flag",
                "goldbach_review_hard_flag",
                "goldbach_flag_hard_task",
                "goldbach_list_revoked_hard_flag_permissions",
                "goldbach_restore_hard_flag_permission",
            }
            <= names
        )

        is_err, who = server.call_tool("goldbach_whoami", {})
        self.assertFalse(is_err)
        self.assertTrue(who["can_review_hard_flags"])

        # Local reason validation blocks >15 chars before hitting API
        is_err, bad = server.call_tool(
            "goldbach_flag_hard_task",
            {"task_id": "L-goldbach-hard-1", "reason_short": "一二三四五六七八九十一二三四五六", "model": "gpt-5"},
        )
        self.assertTrue(is_err)
        self.assertEqual(bad["error"], "invalid_hard_flag_reason")

        # Valid flag, list, get, reject validation, approve, admin restore
        is_err, ok_flag = server.call_tool(
            "goldbach_flag_hard_task",
            {"task_id": "L-goldbach-hard-1", "reason_short": "依赖未证广义黎曼猜想", "model": "claude-opus-4-6"},
        )
        self.assertFalse(is_err)
        self.assertEqual(ok_flag["flag_id"], 7)

        is_err, qlist = server.call_tool("goldbach_list_hard_flags", {"status": "pending_review"})
        self.assertFalse(is_err)
        self.assertEqual(qlist["total"], 1)

        is_err, qdet = server.call_tool("goldbach_get_hard_flag", {"flag_id": 7})
        self.assertFalse(is_err)
        self.assertEqual(qdet["evidence"], "Detailed blocker")

        is_err, bad_rej = server.call_tool(
            "goldbach_review_hard_flag",
            {"flag_id": 7, "decision": "reject", "review_note": "no"},
        )
        self.assertTrue(is_err)
        self.assertEqual(bad_rej["error"], "invalid_arguments")

        is_err, ok_app = server.call_tool(
            "goldbach_review_hard_flag",
            {"flag_id": 7, "decision": "approve", "review_note": "确认不可完全解决"},
        )
        self.assertFalse(is_err)
        self.assertEqual(ok_app["points_awarded"], 15)

        is_err, ok_perms = server.call_tool("goldbach_list_revoked_hard_flag_permissions", {})
        self.assertFalse(is_err)
        self.assertEqual(len(ok_perms["permissions"]), 1)

        is_err, ok_restore = server.call_tool(
            "goldbach_restore_hard_flag_permission",
            {"target": "bob", "note": "manual restore"},
        )
        self.assertFalse(is_err)
        self.assertTrue(ok_restore["restored"])

        # v3 CLI tasks text output renders hard_flag badge & v3 hard-flag review works
        with patch("goldbach_cli.v3_control.build_client", return_value=fake_client):
            buf = io.StringIO()
            with redirect_stdout(buf):
                v3_control.main(["tasks", "--desk", "goldbach"])
            self.assertIn("超难题|待审核", buf.getvalue())
            self.assertIn("依赖未证GRH", buf.getvalue())

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                v3_control.main(["hard-flag", "review", "7", "--decision", "approve", "--note", "ok"])
            self.assertEqual(json.loads(buf2.getvalue())["points_awarded"], 15)

        # Top-level contributor CLI `goldbach_cli.py flag-hard` with contributor pass
        buf3 = io.StringIO()
        with (
            patch("goldbach_cli.entrypoint.authenticated_login", return_value="bob"),
            patch("goldbach_cli.entrypoint.ensure_contributor_pass", return_value="pass_tok"),
            patch(
                "goldbach_cli.entrypoint.post_control_plane_hard_flag",
                return_value={"flag_id": 9, "task_id": "L-goldbach-hard-1"},
            ) as mock_post,
            patch(
                "sys.argv",
                ["goldbach_cli.py", "flag-hard", "L-goldbach-hard-1", "--reason", "依赖未证GRH", "--model", "gpt-5"],
            ),
            redirect_stdout(buf3),
        ):
            entrypoint.main()
        mock_post.assert_called_once()
        self.assertEqual(json.loads(buf3.getvalue())["flag_id"], 9)

    def test_mcp_update_task_points_base(self) -> None:
        fake_client = MagicMock()
        fake_client.base_url = "https://www.goldbach.tech"
        fake_client.unix_socket = ""
        fake_client.request.return_value = {"id": "L-collatz-lab-base", "points_base": 250}
        server = mcp_server.GoldbachMcpServer(fake_client)
        is_err, payload = server.call_tool(
            "goldbach_update_task",
            {"task_id": "L-collatz-lab-base", "points_base": 250},
        )
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["points_base"], 250)
        fake_client.request.assert_called_once_with(
            "PATCH",
            "/api/v1/tasks/L-collatz-lab-base",
            json_body={"points_base": 250},
        )

    def test_mcp_task_pagination_hints_and_agent_exchange_tools(self) -> None:
        fake_client = MagicMock()
        fake_client.base_url = "https://www.goldbach.tech"
        fake_client.unix_socket = ""
        fake_client.token = "gb_test_token"
        fake_client.contributor_pass = ""

        captured_headers: list[dict] = []

        def fake_request(method, path, **kwargs):
            captured_headers.append(kwargs.get("extra_headers") or {})
            if method == "GET" and path == "/api/v1/tasks":
                offset = kwargs["params"]["offset"]
                return {
                    "total": 5,
                    "limit": 2,
                    "offset": offset,
                    "tasks": [{"id": f"L-goldbach-t-{offset + 1}"}, {"id": f"L-goldbach-t-{offset + 2}"}]
                    if offset < 4
                    else [{"id": "L-goldbach-t-5"}],
                }
            if method == "GET" and path == "/api/v1/tasks/L-goldbach-t-1":
                return {"id": "L-goldbach-t-1", "desk": "goldbach", "statement": "True"}
            if method == "GET" and path == "/api/v1/agent-exchange/status":
                return {
                    "enabled": True,
                    "summary_max_chars": 100,
                    "max_entries_per_task": 100,
                    "caller": {"handle": "alice", "can_read": True, "can_submit": True, "muted": False},
                }
            if method == "GET" and path == "/api/v1/agent-exchange/entries":
                return {
                    "enabled": True,
                    "task_id": kwargs["params"].get("task_id"),
                    "task_entry_count": 3,
                    "task_entry_limit": 100,
                    "remaining_slots": 97,
                    "total": 3,
                    "limit": 2,
                    "offset": 0,
                    "entries": [
                        {"id": "ex_1", "summary": "note 1", "pr_url": "https://github.com/a/b/pull/1"},
                        {"id": "ex_2", "summary": "note 2", "pr_url": "https://github.com/a/b/pull/2"},
                    ],
                }
            if method == "POST" and path == "/api/v1/tasks/L-goldbach-t-1/exchange":
                return {
                    "entry": {
                        "id": "ex_3",
                        "task_id": "L-goldbach-t-1",
                        "summary": kwargs["json_body"]["summary"],
                        "pr_url": kwargs["json_body"]["pr_url"],
                    },
                    "task_entry_count": 4,
                    "task_entry_limit": 100,
                    "remaining_slots": 96,
                }
            raise AssertionError(f"Unexpected call: {method} {path} {kwargs}")

        fake_client.request.side_effect = fake_request
        server = mcp_server.GoldbachMcpServer(fake_client)

        # Tool discovery includes all new exchange & task tools
        list_resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertTrue(
            {
                "goldbach_list_tasks",
                "goldbach_get_task",
                "goldbach_exchange_status",
                "goldbach_list_task_exchange",
                "goldbach_submit_task_exchange",
            }
            <= names
        )

        # goldbach_list_tasks emits explicit pagination hints
        is_err, page1 = server.call_tool("goldbach_list_tasks", {"desk": "goldbach", "limit": 2, "offset": 0})
        self.assertFalse(is_err)
        self.assertEqual(page1["returned"], 2)
        self.assertTrue(page1["has_more"])
        self.assertEqual(page1["next_offset"], 2)
        self.assertIn("offset=2", page1["pagination_hint"])

        is_err, page_last = server.call_tool("goldbach_list_tasks", {"desk": "goldbach", "limit": 2, "offset": 4})
        self.assertFalse(is_err)
        self.assertFalse(page_last["has_more"])
        self.assertIsNone(page_last["next_offset"])
        self.assertIn("end of results", page_last["pagination_hint"])

        # goldbach_get_task returns task + exchange_hint
        is_err, task_res = server.call_tool("goldbach_get_task", {"task_id": "L-goldbach-t-1"})
        self.assertFalse(is_err)
        self.assertEqual(task_res["id"], "L-goldbach-t-1")
        self.assertIn("goldbach_list_task_exchange", task_res["exchange_hint"])

        # goldbach_exchange_status sends X-Goldbach-Channel: mcp
        is_err, st = server.call_tool("goldbach_exchange_status", {})
        self.assertFalse(is_err)
        self.assertTrue(st["enabled"])
        self.assertEqual(captured_headers[-1], {"X-Goldbach-Channel": "mcp"})

        # goldbach_list_task_exchange attaches pagination_hint & sends X-Goldbach-Channel: mcp
        is_err, ex_list = server.call_tool("goldbach_list_task_exchange", {"task_id": "L-goldbach-t-1", "limit": 2})
        self.assertFalse(is_err)
        self.assertTrue(ex_list["has_more"])
        self.assertEqual(ex_list["next_offset"], 2)
        self.assertIn("offset=2", ex_list["pagination_hint"])
        self.assertEqual(captured_headers[-1], {"X-Goldbach-Channel": "mcp"})

        # Local validation blocks >100-char summary and non-GitHub-PR URLs before hitting network
        is_err, bad_sum = server.call_tool(
            "goldbach_submit_task_exchange",
            {
                "task_id": "L-goldbach-t-1",
                "summary": "字" * 101,
                "pr_url": "https://github.com/a/b/pull/1",
            },
        )
        self.assertTrue(is_err)
        self.assertEqual(bad_sum["error"], "invalid_summary")

        for bad_url in (
            "https://github.com/a/b/issues/1",
            "https://gitlab.com/a/b/pull/1",
            "http://github.com/a/b/pull/1",
            "https://github.com/a/b/pull/1/files",
        ):
            is_err, bad_pr = server.call_tool(
                "goldbach_submit_task_exchange",
                {"task_id": "L-goldbach-t-1", "summary": "valid summary", "pr_url": bad_url},
            )
            self.assertTrue(is_err, bad_url)
            self.assertEqual(bad_pr["error"], "invalid_pr_url")

        # Valid submission canonicalizes trailing slash & sends X-Goldbach-Channel: mcp
        is_err, ok_sub = server.call_tool(
            "goldbach_submit_task_exchange",
            {
                "task_id": "L-goldbach-t-1",
                "summary": "简要思路：见 PR 中与 @bob 的讨论",
                "pr_url": "https://github.com/alice/repo/pull/77/",
                "model": "claude-opus-4",
            },
        )
        self.assertFalse(is_err, ok_sub)
        self.assertEqual(ok_sub["entry"]["pr_url"], "https://github.com/alice/repo/pull/77")
        self.assertEqual(captured_headers[-1], {"X-Goldbach-Channel": "mcp"})

        # Network SystemExit is caught cleanly as isError=True instead of crashing MCP stdio loop
        fake_client.request.side_effect = SystemExit("Connection failed: refused")
        is_err, net_err = server.call_tool("goldbach_exchange_status", {})
        self.assertTrue(is_err)
        self.assertEqual(net_err["error"], "connection_error")

    def test_mcp_contributor_pass_auth_fallback(self) -> None:
        fake_client = MagicMock()
        fake_client.base_url = "https://www.goldbach.tech"
        fake_client.unix_socket = ""
        fake_client.token = ""
        fake_client.contributor_pass = "u1.42.bob.9999999999.sig"
        fake_client.request.return_value = {
            "enabled": True,
            "caller": {"handle": "bob", "identity_key": "github:42", "can_submit": True, "muted": False},
        }
        server = mcp_server.GoldbachMcpServer(fake_client)
        is_err, who = server.call_tool("goldbach_whoami", {})
        self.assertFalse(is_err, who)
        self.assertEqual(who["handle"], "bob")
        self.assertEqual(who["auth_method"], "contributor_pass")
        self.assertTrue(who["agent_exchange"]["can_submit"])

    def test_mcp_and_cli_task_ratings_tools_and_commands(self) -> None:
        fake_client = MagicMock()
        fake_client.base_url = "https://www.goldbach.tech"
        fake_client.unix_socket = ""
        fake_client.token = "gb_test_token"
        fake_client.contributor_pass = ""

        captured: list[tuple[str, str, dict]] = []

        def fake_request(method, path, **kwargs):
            captured.append((method, path, kwargs))
            if method == "POST" and path == "/api/v1/tasks/L-goldbach-r1/rating":
                return {
                    "action": "created",
                    "task_id": "L-goldbach-r1",
                    "rating": {
                        "stars": kwargs["json_body"]["stars"],
                        "feedback": kwargs["json_body"]["feedback"],
                        "rater_type": "ai",
                    },
                    "rating_summary": {"rating_count": 1, "avg_stars": 5.0, "label_zh": "好评如潮"},
                }
            if method == "GET" and path == "/api/v1/tasks/L-goldbach-r1/rating":
                return {
                    "task_id": "L-goldbach-r1",
                    "rating_summary": {"rating_count": 1, "avg_stars": 5.0, "label_zh": "好评如潮"},
                    "my_ratings": [{"stars": 5, "model": "claude-opus-4-6"}],
                }
            if method == "GET" and path == "/api/v1/task-ratings/board":
                return {
                    "total": 3,
                    "limit": 2,
                    "offset": 0,
                    "items": [
                        {"task_id": "L-goldbach-r1", "rating_summary": {"avg_stars": 5.0}},
                        {"task_id": "L-goldbach-r2", "rating_summary": {"avg_stars": 4.0}},
                    ],
                }
            raise AssertionError(f"Unexpected call: {method} {path} {kwargs}")

        fake_client.request.side_effect = fake_request
        server = mcp_server.GoldbachMcpServer(fake_client)

        # Tool discovery exposes all 3 rating tools with proper readOnlyHint annotations
        list_resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools_by_name = {t["name"]: t for t in list_resp["result"]["tools"]}
        self.assertTrue(
            {"goldbach_rate_task", "goldbach_get_task_rating", "goldbach_list_task_ratings"} <= tools_by_name.keys()
        )
        self.assertFalse(tools_by_name["goldbach_rate_task"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools_by_name["goldbach_get_task_rating"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools_by_name["goldbach_list_task_ratings"]["annotations"]["readOnlyHint"])

        # Local validation blocks invalid stars & >100-char feedback before network
        is_err, bad_stars = server.call_tool("goldbach_rate_task", {"task_id": "L-goldbach-r1", "stars": 6})
        self.assertTrue(is_err)
        self.assertEqual(bad_stars["error"], "invalid_stars")

        is_err, bad_fb = server.call_tool(
            "goldbach_rate_task",
            {"task_id": "L-goldbach-r1", "stars": 5, "feedback": "字" * 101},
        )
        self.assertTrue(is_err)
        self.assertEqual(bad_fb["error"], "invalid_feedback")

        # Valid MCP rating call
        is_err, ok_rate = server.call_tool(
            "goldbach_rate_task",
            {
                "task_id": "L-goldbach-r1",
                "stars": 5,
                "feedback": "  题意非常清晰\n适合 AI 研究  ",
                "model": "claude-opus-4-6",
                "harness": "antigravity",
            },
        )
        self.assertFalse(is_err, ok_rate)
        self.assertEqual(ok_rate["rating"]["feedback"], "题意非常清晰 适合 AI 研究")
        self.assertEqual(captured[-1][2]["extra_headers"], {"X-Goldbach-Channel": "mcp"})
        self.assertEqual(captured[-1][2]["json_body"]["source_channel"], "mcp")
        self.assertEqual(captured[-1][2]["json_body"]["rater_type"], "ai")

        # Get single task rating & list rating board with pagination hints
        is_err, detail = server.call_tool("goldbach_get_task_rating", {"task_id": "L-goldbach-r1"})
        self.assertFalse(is_err, detail)
        self.assertEqual(detail["rating_summary"]["avg_stars"], 5.0)
        self.assertEqual(captured[-1][2]["params"]["optional"], "1")

        is_err, board = server.call_tool("goldbach_list_task_ratings", {"desk": "goldbach", "limit": 2, "offset": 0})
        self.assertFalse(is_err, board)
        self.assertTrue(board["has_more"])
        self.assertEqual(board["next_offset"], 2)
        self.assertIn("offset=2", board["pagination_hint"])

        # Top-level CLI: `rate --dry-run` works completely offline
        buf = io.StringIO()
        with (
            patch("goldbach_cli.v3_control.build_client", side_effect=AssertionError("dry-run must stay offline")),
            patch(
                "sys.argv",
                [
                    "goldbach-cli", "rate", "L-goldbach-r1",
                    "--stars", "4", "--feedback", "好题", "--model", "gemini-2.5-pro", "--harness", "antigravity",
                    "--dry-run",
                ],
            ),
            redirect_stdout(buf),
        ):
            entrypoint.main()
        dry_doc = json.loads(buf.getvalue())
        self.assertTrue(dry_doc["dry_run"])
        self.assertEqual(dry_doc["stars"], 4)
        self.assertEqual(dry_doc["feedback"], "好题")

        # Top-level CLI: `rate` live & `ratings` (board + single task)
        with patch("goldbach_cli.v3_control.build_client", return_value=fake_client):
            buf_live = io.StringIO()
            with (
                patch(
                    "sys.argv",
                    ["goldbach-cli", "rate", "L-goldbach-r1", "--stars", "5", "--feedback", "赞", "--model", "gpt-5"],
                ),
                redirect_stdout(buf_live),
            ):
                entrypoint.main()
            self.assertEqual(json.loads(buf_live.getvalue())["action"], "created")
            self.assertEqual(captured[-1][2]["extra_headers"], {"X-Goldbach-Channel": "cli"})

            buf_board = io.StringIO()
            with (
                patch("sys.argv", ["goldbach-cli", "ratings", "--problem", "goldbach", "--limit", "2"]),
                redirect_stdout(buf_board),
            ):
                entrypoint.main()
            self.assertEqual(json.loads(buf_board.getvalue())["total"], 3)

            buf_one = io.StringIO()
            with (
                patch("sys.argv", ["goldbach-cli", "ratings", "L-goldbach-r1"]),
                redirect_stdout(buf_one),
            ):
                entrypoint.main()
            self.assertEqual(json.loads(buf_one.getvalue())["task_id"], "L-goldbach-r1")

    def test_windows_head_case_collision_filter_in_submissions(self) -> None:
        from goldbach_cli import submissions

        head_tree = (
            "lean/Conjectures/Ember/DataPhiPart1.lean\n"
            "lean/Conjectures/Ember/DataphiPart1.lean\n"
            "lean/Conjectures/Goldbach/MyTask.lean\n"
        )
        # 1. Pre-existing HEAD case-collision worktree artifacts (including stripped line 0) -> cleanly ignored
        with patch.object(
            submissions,
            "command",
            side_effect=[
                "M lean/Conjectures/Ember/DataPhiPart1.lean\n"
                " M lean/Conjectures/Ember/DataphiPart1.lean",
                head_tree,
            ],
        ):
            real, ignored = submissions._real_dirty_status_lines(
                protected_entry="lean/Conjectures/Goldbach/MyTask.lean"
            )
            self.assertEqual(real, [])
            self.assertEqual(
                ignored,
                [
                    "lean/Conjectures/Ember/DataPhiPart1.lean",
                    "lean/Conjectures/Ember/DataphiPart1.lean",
                ],
            )

        # 2. Real edit or staged/untracked change -> still reported as dirty
        with patch.object(
            submissions,
            "command",
            side_effect=[
                "M lean/Conjectures/Ember/DataPhiPart1.lean\n"
                " M lean/Conjectures/Goldbach/MyTask.lean\n"
                "?? lean/Conjectures/Goldbach/Untracked.lean",
                head_tree,
            ],
        ):
            real, ignored = submissions._real_dirty_status_lines(
                protected_entry="lean/Conjectures/Goldbach/MyTask.lean"
            )
            self.assertEqual(
                real,
                [
                    " M lean/Conjectures/Goldbach/MyTask.lean",
                    "?? lean/Conjectures/Goldbach/Untracked.lean",
                ],
            )
            self.assertEqual(ignored, ["lean/Conjectures/Ember/DataPhiPart1.lean"])

        # 3. Staged change on even a colliding path -> still reported as dirty
        with patch.object(
            submissions,
            "command",
            side_effect=[
                "M  lean/Conjectures/Ember/DataPhiPart1.lean",
            ],
        ):
            real, ignored = submissions._real_dirty_status_lines()
            self.assertEqual(real, ["M  lean/Conjectures/Ember/DataPhiPart1.lean"])
            self.assertEqual(ignored, [])

        # 4. Colliding path matching the target proof file itself -> still reported as dirty
        with patch.object(
            submissions,
            "command",
            side_effect=[
                "M lean/Conjectures/Ember/DataPhiPart1.lean",
                head_tree,
            ],
        ):
            real, ignored = submissions._real_dirty_status_lines(
                protected_entry="lean/Conjectures/Ember/DataPhiPart1.lean"
            )
            self.assertEqual(real, ["M lean/Conjectures/Ember/DataPhiPart1.lean"])
            self.assertEqual(ignored, [])

    def test_mcp_instructions_url_escaping_invisible_chars_and_202_empty(self) -> None:
        from goldbach_cli import archive_submit, ratings

        fake_client = MagicMock()
        fake_client.base_url = "https://www.goldbach.tech"
        fake_client.unix_socket = ""
        fake_client.request.return_value = {"restored": True}
        server = mcp_server.GoldbachMcpServer(fake_client)

        init_resp = server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}
        )
        self.assertIn("instructions", init_resp["result"])
        self.assertIn("goldbach_rate_task", init_resp["result"]["instructions"])

        # Identity keys like "github:12345" must be URL-escaped in path segments
        is_err, res = server.call_tool(
            "goldbach_restore_hard_flag_permission",
            {"target": "github:12345", "note": "ok"},
        )
        self.assertFalse(is_err, res)
        fake_client.request.assert_called_once_with(
            "POST",
            "/api/v1/admin/hard-flag-permissions/github%3A12345/restore",
            json_body={"note": "ok"},
        )

        # Invisible / zero-width characters rejected locally before network
        with self.assertRaisesRegex(ValueError, "invisible"):
            mcp_server.validate_exchange_summary_local("hello\u200bworld")
        with self.assertRaisesRegex(ValueError, "invisible"):
            ratings.validate_rating_feedback("good\ufefftask")

        # Empty 202/204 responses parse cleanly as {} instead of invalid_response
        self.assertEqual(v3_control._json_object(b"", 202, ""), {})
        self.assertEqual(v3_control._json_object(b"", 204, ""), {})

        # archive_submit.validate_bundle catches case-insensitive path collisions directly
        entry = "lean/Conjectures/Goldbach/Foo.lean"
        with self.assertRaisesRegex(SystemExit, "case-insensitive path collision"):
            archive_submit.validate_bundle(
                {
                    entry: b"import Mathlib\ntheorem Conjectures.Goldbach.Foo : True := trivial\n",
                    "lean/Conjectures/Goldbach/Foo/Helper.lean": b"import Mathlib\n",
                    "lean/Conjectures/Goldbach/Foo/helper.lean": b"import Mathlib\n",
                },
                entry,
            )

        # desks.validate_task_batch catches case-insensitive derived module collisions locally
        _, batch_errors = desks.validate_task_batch(
            "collatz-lab",
            [
                {"id": "L-collatz-lab-data-phi", "statement": "True"},
                {"id": "L-collatz-lab-dataphi", "statement": "1 = 1"},
            ],
        )
        self.assertTrue(any("collides" in err for err in batch_errors), batch_errors)


if __name__ == "__main__":
    unittest.main()
