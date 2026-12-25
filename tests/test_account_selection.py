"""Synthetic site, credential and wire-format tests. No user login or network."""

import argparse
import gzip
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from goldbach_cli import http_auth, mcp_server, v3_control as v3


class AccountSelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "goldbach" / "auth-v1.json"
        env = patch.dict(os.environ, {"XDG_STATE_HOME": tmp.name, "XDG_CONFIG_HOME": tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_switching_desks_does_not_reuse_another_site_or_account(self):
        expires = int(time.time()) + 9000
        for site, tag in ((v3.DEFAULT_URL, "a"), ("https://test.invalid", "b")):
            with patch.object(http_auth, "SITE", site):
                http_auth.save_cached_contributor_pass("Alice", f"pass-{tag}", 1, expires)
                self.assertEqual(http_auth.load_cached_contributor_pass("ALICE"), f"pass-{tag}")
                self.assertEqual(http_auth.load_latest_cached_contributor_pass("bob"), "")
        self.assertEqual(http_auth.load_latest_cached_contributor_pass(site=v3.DEFAULT_URL), "pass-a")
        self.assertEqual(http_auth.load_latest_cached_contributor_pass(site="https://test.invalid"), "pass-b")
        self.assertEqual(http_auth.load_latest_cached_contributor_pass(site="https://unknown.invalid"), "")
        self.assertEqual(mcp_server.build_mcp_client(url="https://unknown.invalid").contributor_pass, "")
        with patch.object(v3, "SITE", "https://test.invalid"):
            self.assertEqual(mcp_server.build_mcp_client(url=v3.SITE).contributor_pass, "pass-b")

    def test_legacy_primary_cache_and_expiration(self):
        self.store.parent.mkdir()
        expires = int(time.time()) + 9000
        self.store.write_text(json.dumps({
            "alice": {"contributor_pass": "live", "expires_at": expires},
            "bob": {"contributor_pass": "expired", "updated_at": expires, "expires_at": 3},
        }), encoding="utf-8")
        self.assertEqual(http_auth.load_latest_cached_contributor_pass(site=v3.DEFAULT_URL), "live")
        with patch.object(v3, "SITE", "https://desk.invalid"), patch.object(http_auth, "SITE", v3.SITE):
            self.assertFalse(http_auth.load_cached_contributor_pass("alice"))
            self.assertFalse(mcp_server.build_mcp_client(url=v3.SITE).contributor_pass)
            v3.save_config({"url": v3.SITE})
            self.assertFalse(v3.build_client(argparse.Namespace()).contributor_pass)

    def test_environment_token_and_saved_socket_do_not_override_a_different_site(self):
        v3.save_config({"token": "old", "url": "https://one.invalid", "unix_socket": "first.sock"})
        with patch.dict(os.environ, {"GB_TOKEN": "new", "GB_URL": "https://two.invalid"}):
            chosen = mcp_server.build_mcp_client()
            self.assertEqual((chosen.token, chosen.unix_socket), ("new", ""))
            other = v3.build_client(argparse.Namespace(url="https://three.invalid"), warn=False)
            self.assertEqual((other.token, other.contributor_pass, other.unix_socket), ("", "", ""))
            explicit = mcp_server.build_mcp_client(contributor_pass="explicit")
            self.assertEqual((explicit.contributor_pass, explicit.token), ("explicit", ""))
        saved = v3.build_client(argparse.Namespace())
        self.assertEqual((saved.token, saved.unix_socket), ("old", "first.sock"))

    def test_gb_login_uses_environment_or_either_explicit_flag_position(self):
        for argv, selected in ((["login"], "from-env"), (["--token", "before", "login"], "before"),
                               (["login", "--token", "after"], "after")):
            out = io.StringIO()
            with self.subTest(argv=argv), patch.dict(os.environ, {
                "GB_URL": "https://example.invalid/", "GB_TOKEN": "from-env"
            }), patch.object(v3.Client, "request", return_value={"handle": "bob", "scopes": ["read"]}), (
                redirect_stdout(out)
            ):
                v3.main(argv)
                config = v3.load_config()
                self.assertEqual((config["url"], config["token"]), ("https://example.invalid", selected))
                self.assertNotIn(selected, out.getvalue())

    def test_login_does_not_save_an_invalid_or_failed_response(self):
        with self.assertRaisesRegex(SystemExit, "GB_TOKEN"):
            v3.main(["login"])
        with patch.object(v3.Client, "request", return_value={}), self.assertRaisesRegex(SystemExit, "not saved"):
            v3.main(["login", "--token", "x"])
        self.assertEqual(v3.load_config(), {})

    def test_whoami_contributor_checks_identity_without_claiming_bearer_scopes(self):
        out = io.StringIO()
        with patch.object(v3.Client, "request", return_value={
            "authenticated": True, "handle": "dev", "can_flag": True, "scopes": ["publish"],
        }) as request, redirect_stdout(out):
            v3.main(["--contributor-pass", "example", "whoami"])
        request.assert_called_once_with("GET", "/api/v1/hard-flags/my-permission")
        self.assertEqual(json.loads(out.getvalue()), {"handle": "dev", "auth_method": "contributor_pass", "scopes": []})

    def test_prepare_out_never_truncates_existing_work(self):
        out = self.root / "MyProof.lean"
        out.write_bytes(b"do not replace")
        with patch.object(v3.Client, "request", return_value={
            "task": {"id": "L-demo", "statement": "True"}, "template": "new",
            "target_module": "Conjectures.Goldbach.MyProof", "target_file": "lean/Conjectures/Goldbach/MyProof.lean",
        }), self.assertRaisesRegex(SystemExit, "already exists"):
            v3.main(["prepare", "L-demo", "--out", str(self.root)])
        self.assertEqual(out.read_bytes(), b"do not replace")


class ResponseTests(unittest.TestCase):
    def test_no_raw_html_empty_or_invalid_json_success(self):
        for data, enc in ((b"<html>private</html>", ""), (b"not-json", ""), (b"", ""),
                          (b"[]", ""), (gzip.compress(b"{}")[:-4], "gzip")):
            with self.subTest(data=data), self.assertRaises(v3.ApiError) as ctx:
                v3._json_object(data, 200, enc)
            self.assertEqual(ctx.exception.code, "invalid_response")
            self.assertNotIn("private", str(ctx.exception))

    def test_gzip_error_keeps_the_actionable_reason(self):
        data = {"error": "task_closed", "reason": "closed", "hint": "check queue", "details": {"id": "L-x"}}
        with self.assertRaises(v3.ApiError) as ctx:
            v3._json_object(gzip.compress(json.dumps(data).encode()), 409, "gzip")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "task_closed")
        self.assertEqual(ctx.exception.details, data["details"])
        self.assertIn("check queue", str(ctx.exception))

    def test_bad_index_does_not_become_an_empty_success_or_a_cache_hit(self):
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.headers = {"ETag": '"one"'}
        response.__enter__.return_value.read.return_value = b'{"message":"please sign in"}'
        with tempfile.TemporaryDirectory() as tmp, patch.object(v3, "urlopen", return_value=response) as get:
            with self.assertRaisesRegex(v3.ApiError, "invalid_index"):
                v3.Client("https://example.invalid", token="secret").fetch_verified_imports(cache_dir=Path(tmp))
            self.assertIsNone(get.call_args.args[0].get_header("Authorization"))
            self.assertEqual(list(Path(tmp).iterdir()), [])
