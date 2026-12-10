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

        bad_digits = desks.validate_desk_spec_local(_sample_spec(slug="collatz-3"))
        self.assertFalse(bad_digits["ok"])

        bad_mat = desks.validate_desk_spec_local(
            _sample_spec(materials=[{"zh": "资料", "en": "Ref", "url": "javascript:alert(1)"}])
        )
        self.assertFalse(bad_mat["ok"])
        self.assertTrue(any("materials[0].url" in e for e in bad_mat["errors"]))

        bad_task_prefix = desks.validate_desk_spec_local(
            _sample_spec(tasks=[{"id": "L-other-foo", "statement": "1 = 1"}])
        )
        self.assertFalse(bad_task_prefix["ok"])
        self.assertTrue(any("must start with 'L-collatz-lab-'" in e for e in bad_task_prefix["errors"]))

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


if __name__ == "__main__":
    unittest.main()
