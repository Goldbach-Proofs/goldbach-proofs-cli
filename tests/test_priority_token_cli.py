from __future__ import annotations

import argparse
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from goldbach_cli import http_auth, lean_guard, v3_control


class PriorityTokenCliTests(unittest.TestCase):
    def test_resolve_priority_token_precedence_and_origin_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td) / "goldbach-v3"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "config.json").write_text(
                json.dumps({"url": "https://www.goldbach.tech", "token": "gb_saved_tok_123"}),
                encoding="utf-8",
            )
            base_env = {"XDG_CONFIG_HOME": td}
            with mock.patch.dict(os.environ, base_env, clear=True):
                # Saved token matches goldbach.tech and movan.tech alias
                self.assertEqual(
                    http_auth.resolve_priority_token(target_url="https://www.goldbach.tech/api/v1/desk-upload"),
                    "gb_saved_tok_123",
                )
                self.assertEqual(
                    http_auth.resolve_priority_token(target_url="https://movan.tech/api/v1/desk-upload"),
                    "gb_saved_tok_123",
                )
                # Saved prod token is NOT leaked to staging, plaintext http, port mismatch, or untrusted host
                self.assertEqual(
                    http_auth.resolve_priority_token(target_url="https://staging.goldbach.tech/api/v1/desk-upload"),
                    "",
                )
                self.assertEqual(
                    http_auth.resolve_priority_token(target_url="http://www.goldbach.tech/api/v1/desk-upload"),
                    "",
                )
                self.assertEqual(
                    http_auth.resolve_priority_token(target_url="https://www.goldbach.tech:8443/api/v1/desk-upload"),
                    "",
                )
                self.assertEqual(
                    http_auth.resolve_priority_token(target_url="https://evil.example/api/v1/desk-upload"),
                    "",
                )

            with mock.patch.dict(
                os.environ,
                {"XDG_CONFIG_HOME": td, "GB_TOKEN": "gb_env_gb", "GOLDBACH_TOKEN": "gb_env_goldbach"},
                clear=True,
            ):
                # Explicit wins over env when target_url matches SITE
                self.assertEqual(
                    http_auth.resolve_priority_token("gb_explicit_tok", target_url="https://www.goldbach.tech/x"),
                    "gb_explicit_tok",
                )
                # GOLDBACH_TOKEN wins over GB_TOKEN
                self.assertEqual(
                    http_auth.resolve_priority_token(target_url="https://www.goldbach.tech/x"),
                    "gb_env_goldbach",
                )
                # Env & explicit tokens are NOT leaked to untrusted third-party upload URLs
                self.assertEqual(
                    http_auth.resolve_priority_token(target_url="https://evil.example/upload"),
                    "",
                )
                self.assertEqual(
                    http_auth.resolve_priority_token("gb_explicit_tok", target_url="https://evil.example/upload"),
                    "",
                )

            with mock.patch.dict(
                os.environ,
                {"XDG_CONFIG_HOME": td, "GB_TOKEN": "gb_env_gb"},
                clear=True,
            ):
                self.assertEqual(
                    http_auth.resolve_priority_token(target_url="https://www.goldbach.tech/x"),
                    "gb_env_gb",
                )

            # Non-gb_ tokens are ignored
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": td, "GOLDBACH_TOKEN": "not_a_gb_token"}, clear=True):
                self.assertEqual(
                    http_auth.resolve_priority_token("bad_tok", target_url="https://evil.example/x"),
                    "",
                )

    def test_upload_private_bundle_attaches_priority_headers(self) -> None:
        captured: list[dict[str, str]] = []

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        class _FakeOpener:
            def open(self, req, timeout=120):
                captured.append(dict(req.header_items()))
                return _FakeResp(json.dumps({"ok": True, "priority": 10, "queue": "priority"}).encode("utf-8"))

        with tempfile.TemporaryDirectory() as td:
            bundle_path = Path(td) / "bundle.gbdl.gz"
            bundle_path.write_bytes(b"dummy-bundle")
            with mock.patch("urllib.request.build_opener", return_value=_FakeOpener()):
                res = lean_guard.upload_private_bundle(
                    "https://www.goldbach.tech/api/v1/desk-upload",
                    "ticket-123",
                    bundle_path,
                    priority_token="gb_publish_tok",
                )
                self.assertEqual(res["priority"], 10)
                self.assertEqual(captured[-1].get("X-goldbach-token"), "gb_publish_tok")
                self.assertNotIn("X-goldbach-no-priority", captured[-1])

                lean_guard.upload_private_bundle(
                    "https://www.goldbach.tech/api/v1/desk-upload",
                    "ticket-123",
                    bundle_path,
                    priority_token="gb_publish_tok",
                    no_priority=True,
                )
                self.assertNotIn("X-goldbach-token", captured[-1])
                self.assertEqual(captured[-1].get("X-goldbach-no-priority"), "1")

    def test_v3_build_client_accepts_goldbach_token_and_cmd_submit_no_priority(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lean_file = Path(td) / "TaskTest.lean"
            lean_file.write_text("theorem demo : True := trivial\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": td, "GOLDBACH_TOKEN": "gb_from_goldbach_env"}, clear=True):
                ns = argparse.Namespace(url=None, token=None, unix_socket=None)
                cli = v3_control.build_client(ns)
                self.assertEqual(cli.token, "gb_from_goldbach_env")

            calls: list[tuple[str, str, dict | None, dict | None]] = []

            class _FakeClient:
                def request(self, method, path, *, params=None, json_body=None, raw_body=None, content_type=None, timeout=60.0):
                    calls.append((method, path, params, json_body))
                    if path == "/api/v1/prepare":
                        return {"target_file": "lean/Conjectures/Cuts/TaskTest.lean", "task": {"imports": []}}
                    if path == "/api/v1/policy":
                        return {}
                    if path == "/verified-imports.json":
                        return {}
                    if path == "/api/v1/submissions":
                        return {
                            "submission_id": "sub_123",
                            "file_count": 1,
                            "total_bytes": 28,
                            "priority": 0,
                            "queue": "normal",
                        }
                    raise AssertionError(f"unexpected path {path}")

            parser = v3_control.build_parser(prog="gb")
            parsed = parser.parse_args(
                ["submit", "L-goldbach-test", str(lean_file), "--skip-preflight", "--no-priority"]
            )
            self.assertTrue(parsed.no_priority)

            with (
                mock.patch.dict(os.environ, {"XDG_STATE_HOME": td}, clear=False),
                mock.patch.object(v3_control, "build_client", return_value=_FakeClient()),
                mock.patch("sys.stdout", new_callable=io.StringIO),
            ):
                v3_control.cmd_submit(parsed)

            sub_calls = [c for c in calls if c[1] == "/api/v1/submissions"]
            self.assertEqual(len(sub_calls), 1)
            self.assertTrue(sub_calls[0][3].get("no_priority"))


if __name__ == "__main__":
    unittest.main()
