"""Tests for research desk CLI commands (`v3 desk ...`), launch helpers, and local stdio MCP server."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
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


class McpServerTests(unittest.TestCase):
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
            return 200, "application/json", b'{"ok":true}'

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
        is_err, payload = server.call_tool("goldbach_create_desk", _sample_spec())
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


if __name__ == "__main__":
    unittest.main()
