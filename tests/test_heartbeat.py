"""Unit tests for self-healing display heartbeats (report / renew-report / heartbeat loop)."""

from __future__ import annotations

import gzip
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import entrypoint, heartbeat, http_auth, v3_control
from goldbach_cli.http_auth import DeskRefusal


class HeartbeatSelfHealTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Path(directory.name) / "display-reports-v1.json"
        store_path = patch.object(heartbeat, "user_display_report_store_path", return_value=self.store)
        store_path.start()
        self.addCleanup(store_path.stop)

    def test_report_auto_switches_on_409_from_legacy_server_and_persists_state(self) -> None:
        calls: list[tuple[str, dict, str]] = []

        def fake_desk(action, data, token=None, *, problem="goldbach", auth_pass=None):
            calls.append((action, dict(data), problem))
            if action == "display-register":
                raise DeskRefusal(
                    "display-register",
                    409,
                    "already_reporting",
                    details={"error": "already_reporting", "lease_id": 42, "desk": "goldbach", "gap": "L-goldbach-old"},
                )
            if action == "display-switch":
                return {"lease_id": 43, "gap": data["gap"], "expires_at": 10_000}
            raise AssertionError(f"unexpected action {action}")

        with patch.object(heartbeat, "desk", side_effect=fake_desk):
            res = heartbeat.report_task(
                "L-goldbach-new",
                problem="goldbach",
                handle="alice",
                auth_pass="pass",
            )

        self.assertEqual(res["lease_id"], 43)
        self.assertEqual(res["replaced_lease_id"], 42)
        self.assertEqual(calls[0], ("display-register", {"gap": "L-goldbach-new", "replace": True}, "goldbach"))
        self.assertEqual(calls[1], ("display-switch", {"gap": "L-goldbach-new", "lease_id": 42}, "goldbach"))
        saved = heartbeat.lookup_display_report("alice", 43)
        self.assertEqual(saved["gap"], "L-goldbach-new")
        self.assertEqual(saved["current_lease_id"], 43)

    def test_report_respects_no_replace_strict_mode(self) -> None:
        def fake_desk(action, data, token=None, *, problem="goldbach", auth_pass=None):
            self.assertNotIn("replace", data)
            raise DeskRefusal(
                "display-register",
                409,
                "already_reporting",
                details={"error": "already_reporting", "lease_id": 42, "desk": "goldbach", "gap": "L-goldbach-old"},
            )

        with patch.object(heartbeat, "desk", side_effect=fake_desk):
            with self.assertRaises(DeskRefusal) as cm:
                heartbeat.report_task(
                    "L-goldbach-new",
                    problem="goldbach",
                    handle="alice",
                    auth_pass="pass",
                    auto_replace=False,
                )
        self.assertEqual(cm.exception.status, 409)

    def test_renew_self_heals_on_410_and_remaps_old_lease_id_for_external_loops(self) -> None:
        heartbeat.record_display_report("alice", "goldbach", "L-goldbach-001", 100, now=1000)
        calls: list[tuple[str, dict]] = []

        def fake_desk(action, data, token=None, *, problem="goldbach", auth_pass=None):
            calls.append((action, dict(data)))
            if action == "display-renew" and data["lease_id"] == 100:
                raise DeskRefusal("display-renew", 410, "display_lease_inactive")
            if action == "display-register":
                return {"lease_id": 200, "gap": data["gap"], "expires_at": 1180, "elapsed_seconds": 0}
            if action == "display-renew" and data["lease_id"] == 200:
                return {"lease_id": 200, "gap": "L-goldbach-001", "expires_at": 1240, "elapsed_seconds": 60}
            raise AssertionError(f"unexpected call {action} {data}")

        with patch.object(heartbeat, "desk", side_effect=fake_desk):
            # Tick 1: external loop passes old ID 100 -> 410 -> auto re-registers 200.
            rec = heartbeat.renew_task_report(100, problem="goldbach", handle="alice", auth_pass="pass")
            self.assertEqual(rec["lease_id"], 200)
            self.assertTrue(rec["recovered"])
            self.assertEqual(rec["previous_lease_id"], 100)

            # Tick 2: external loop STILL passes old ID 100 -> CLI transparently uses 200!
            tick2 = heartbeat.renew_task_report(100, problem="goldbach", handle="alice", auth_pass="pass")
            self.assertEqual(tick2["lease_id"], 200)
            self.assertEqual(tick2["elapsed_seconds"], 60)

        self.assertEqual(
            calls,
            [
                ("display-renew", {"lease_id": 100, "gap": "L-goldbach-001", "auto_recover": True}),
                ("display-register", {"gap": "L-goldbach-001"}),
                ("display-renew", {"lease_id": 200, "gap": "L-goldbach-001", "auto_recover": True}),
            ],
        )

    def test_renew_does_not_hijack_different_active_task_unless_replace_set(self) -> None:
        heartbeat.record_display_report("alice", "goldbach", "L-goldbach-old", 100, now=1000)

        def fake_desk(action, data, token=None, *, problem="goldbach", auth_pass=None):
            if action == "display-renew":
                raise DeskRefusal(
                    "display-renew",
                    409,
                    "already_reporting",
                    details={"error": "already_reporting", "lease_id": 500, "desk": "erdos", "gap": "L-erdos-new"},
                )
            raise AssertionError(f"should not hijack: {action}")

        with patch.object(heartbeat, "desk", side_effect=fake_desk):
            with self.assertRaises(DeskRefusal) as cm:
                heartbeat.renew_task_report(100, problem="goldbach", handle="alice", auth_pass="pass")
        self.assertEqual(cm.exception.reason, "already_reporting")

    def test_renew_clears_local_state_on_task_closed(self) -> None:
        heartbeat.record_display_report("alice", "goldbach", "L-goldbach-001", 100, now=1000)

        def fake_desk(action, data, token=None, *, problem="goldbach", auth_pass=None):
            raise DeskRefusal("display-renew", 409, "task_closed", details={"task_closed": True, "gap_status": "proved"})

        with patch.object(heartbeat, "desk", side_effect=fake_desk):
            with self.assertRaises(DeskRefusal) as cm:
                heartbeat.renew_task_report(100, problem="goldbach", handle="alice", auth_pass="pass")
        self.assertEqual(cm.exception.reason, "task_closed")
        self.assertIsNone(heartbeat.lookup_display_report("alice", 100))
        self.assertIsNone(heartbeat.lookup_display_report("alice"))

    def test_desk_retries_transient_503_for_display_endpoints(self) -> None:
        attempts = {"n": 0}

        class _FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return b'{"lease_id": 77, "gap": "L-goldbach-001"}'

        class _FakeOpener:
            def open(self, req, timeout=30):
                attempts["n"] += 1
                if attempts["n"] < 3:
                    raise urllib.error.HTTPError(
                        req.full_url, 503, "Service Unavailable", {}, io.BytesIO(b'{"error":"busy"}')
                    )
                return _FakeResp()

        with patch.object(http_auth.urllib.request, "build_opener", return_value=_FakeOpener()), \
             patch.object(http_auth.time, "sleep") as sleep_mock:
            res = http_auth.desk("display-renew", {"lease_id": 77}, problem="goldbach", auth_pass="pass")

        self.assertEqual(res["lease_id"], 77)
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(sleep_mock.call_count, 2)

    def test_heartbeat_loop_survives_503_and_410_then_stops_on_task_closed(self) -> None:
        seq = [
            {"lease_id": 10, "gap": "L-goldbach-001", "expires_at": 1180},
            DeskRefusal("display-renew", 503, "service_unavailable"),
            DeskRefusal("display-renew", 410, "display_lease_inactive"),
            {"lease_id": 11, "gap": "L-goldbach-001", "expires_at": 1300},
            DeskRefusal("display-renew", 409, "task_closed", details={"task_closed": True}),
        ]
        idx = {"i": 0}

        def fake_desk(action, data, token=None, *, problem="goldbach", auth_pass=None):
            item = seq[idx["i"]]
            idx["i"] += 1
            if isinstance(item, BaseException):
                raise item
            return item

        out = io.StringIO()
        err = io.StringIO()
        sleeps: list[float] = []
        with patch.object(heartbeat, "desk", side_effect=fake_desk), \
             redirect_stdout(out), redirect_stderr(err):
            with self.assertRaises(DeskRefusal) as cm:
                heartbeat.run_heartbeat_loop(
                    "L-goldbach-001",
                    problem="goldbach",
                    handle="alice",
                    auth_pass_fn=lambda: "pass",
                    interval=60,
                    sleep_fn=lambda s: sleeps.append(s),
                )
        self.assertEqual(cm.exception.reason, "task_closed")
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual([line["lease_id"] for line in lines], [10, 11])
        self.assertTrue(lines[1].get("recovered"))
        self.assertIn("503", err.getvalue())

    def test_heartbeat_loop_wraps_foreground_worker_without_polluting_stdout(self) -> None:
        def fake_desk(action, data, token=None, *, problem="goldbach", auth_pass=None):
            return {"lease_id": 88, "gap": "L-goldbach-001", "expires_at": 9999}

        out = io.StringIO()
        err = io.StringIO()
        with patch.object(heartbeat, "desk", side_effect=fake_desk), \
             redirect_stdout(out), redirect_stderr(err):
            rc = heartbeat.run_heartbeat_loop(
                "L-goldbach-001",
                problem="goldbach",
                handle="alice",
                auth_pass_fn=lambda: "pass",
                interval=60,
                worker_argv=[sys.executable, "-c", "import sys; sys.exit(0)"],
            )
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")

    def test_entrypoint_renew_report_accepts_optional_lease_id_and_gap(self) -> None:
        buf = io.StringIO()
        with (
            patch.object(entrypoint, "authenticated_login", return_value="alice"),
            patch.object(entrypoint, "ensure_contributor_pass", return_value="pass"),
            patch.object(entrypoint, "renew_task_report", return_value={"lease_id": 55, "gap": "L-goldbach-001"}) as renew_mock,
            patch.object(sys, "argv", ["goldbach_cli.py", "renew-report", "--gap", "L-goldbach-001"]),
            redirect_stdout(buf),
        ):
            entrypoint.main()
        renew_mock.assert_called_once_with(
            None,
            problem="goldbach",
            gap="L-goldbach-001",
            handle="alice",
            auth_pass="pass",
            auto_recover=True,
            auto_replace=False,
        )
        self.assertEqual(json.loads(buf.getvalue())["lease_id"], 55)

    def test_desk_and_v3_client_send_gzip_and_decompress_responses(self) -> None:
        seen_headers: list[dict] = []

        class _GzipResp:
            status = 200
            headers = {"Content-Type": "application/json; charset=utf-8", "Content-Encoding": "gzip"}

            def __init__(self, payload: bytes):
                self._payload = gzip.compress(payload)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n=None):
                return self._payload if n is None else self._payload[:n]

        class _DeskOpener:
            def open(self, req, timeout=30):
                seen_headers.append(dict(req.header_items()))
                return _GzipResp(b'{"lease_id": 99, "gap": "L-goldbach-001"}')

        with patch.object(http_auth.urllib.request, "build_opener", return_value=_DeskOpener()):
            res = http_auth.desk("display-renew", {"lease_id": 99}, problem="goldbach", auth_pass="pass")
        self.assertEqual(res["lease_id"], 99)
        self.assertEqual(seen_headers[-1].get("Accept-encoding"), "gzip")

        def fake_urlopen(req, timeout=60):
            seen_headers.append(dict(req.header_items()))
            return _GzipResp(b'{"total": 2, "tasks": [{"id": "L-goldbach-001"}]}')

        client = v3_control.Client("https://www.goldbach.tech")
        with patch.object(v3_control, "urlopen", side_effect=fake_urlopen):
            v3_res = client.request("GET", "/api/v1/tasks", params={"limit": 20})
        self.assertEqual(v3_res["total"], 2)
        self.assertEqual(seen_headers[-1].get("Accept-encoding"), "gzip")

    def test_load_public_json_and_v3_get_respect_429_retry_after(self) -> None:
        calls = {"n": 0}

        class _OkResp:
            status = 200
            headers = {"Content-Type": "application/json"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"tasks": []}'

        class _Opener429:
            def open(self, req, timeout=30):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise urllib.error.HTTPError(
                        req.full_url, 429, "Too Many Requests", {"Retry-After": "7"}, io.BytesIO(b'{"error":"rate_limited"}')
                    )
                return _OkResp()

        with patch.object(http_auth.time, "sleep") as sleep_mock:
            data = http_auth.load_public_json(_Opener429(), "https://www.goldbach.tech/api/tasks?limit=20")
        self.assertEqual(data, {"tasks": []})
        sleep_mock.assert_called_once_with(7.0)

        v3_calls = {"n": 0}

        def fake_urlopen(req, timeout=60):
            v3_calls["n"] += 1
            if v3_calls["n"] == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 429, "Too Many Requests", {"Retry-After": "9"}, io.BytesIO(b'{"error":"rate_limited"}')
                )
            return _OkResp()

        client = v3_control.Client("https://www.goldbach.tech")
        with patch.object(v3_control, "urlopen", side_effect=fake_urlopen), \
             patch.object(v3_control.time, "sleep") as sleep_mock:
            out = client.request("GET", "/api/v1/tasks", params={"limit": 20})
        self.assertEqual(out, {"tasks": []})
        sleep_mock.assert_called_once_with(9.0)

    def test_heartbeat_loop_resets_lease_on_410_and_stops_on_non_retryable_4xx(self) -> None:
        # Unhandled 410 resets current_lease_id so next tick calls report_task instead of looping on dead ID.
        seen_actions: list[str] = []

        def fake_report(gap, **kwargs):
            seen_actions.append("report")
            return {"lease_id": 10 if len(seen_actions) == 1 else 20, "gap": gap}

        def fake_renew(lease_id, **kwargs):
            seen_actions.append(f"renew:{lease_id}")
            if lease_id == 10:
                raise DeskRefusal("display-renew", 410, "display_lease_inactive")
            raise DeskRefusal("display-renew", 409, "stale_display_lease")

        sleeps: list[float] = []
        with patch.object(heartbeat, "report_task", side_effect=fake_report), \
             patch.object(heartbeat, "renew_task_report", side_effect=fake_renew), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(DeskRefusal) as cm:
                heartbeat.run_heartbeat_loop(
                    "L-goldbach-001",
                    problem="goldbach",
                    handle="alice",
                    auth_pass_fn=lambda: "pass",
                    interval=60,
                    sleep_fn=lambda s: sleeps.append(s),
                )
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(seen_actions, ["report", "renew:10", "report", "renew:20"])

        # Repeated 401 must stop after 1 pass refresh instead of looping forever.
        auth_calls = {"n": 0}
        with patch.object(heartbeat, "report_task", side_effect=DeskRefusal("display-register", 401, "expired")), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(DeskRefusal) as cm:
                heartbeat.run_heartbeat_loop(
                    "L-goldbach-001",
                    problem="goldbach",
                    handle="alice",
                    auth_pass_fn=lambda: (auth_calls.__setitem__("n", auth_calls["n"] + 1) or "expired-pass"),
                    interval=60,
                    sleep_fn=lambda _s: None,
                )
        self.assertEqual(cm.exception.status, 401)
        self.assertEqual(auth_calls["n"], 2)


if __name__ == "__main__":
    unittest.main()
