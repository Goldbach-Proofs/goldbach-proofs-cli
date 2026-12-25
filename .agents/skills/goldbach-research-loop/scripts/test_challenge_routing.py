"""Exercise the public routing commands against synthetic read-only HTTP responses."""
import contextlib
import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

import desk_api
import mols_release_gate as gate
import test_mols_execution as samples


BASE = "https://test.invalid"


def utc():
    return datetime.now(timezone.utc).isoformat()


def contract(desk):
    return dict(base=BASE, desk=desk, cohort="dynamic", contract_revision="b" * 40,
                policy_version="v3.2", checked_at=utc(), attested_by="FixtureMaintainer",
                deployment_ref="offline fixture release manifest",
                capabilities=dict(dynamic_creation=True, mixed_discovery=True, exclude_challenges=True,
                                  auto_excluded=True, shortlist_excluded=True, explicit_id=True))


class CommandCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"GOLDBACH_BASE": BASE, "XDG_STATE_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.t = dict(desk="collatz", id="L-collatz-main", statement="by\n  exact True",
                      challenge_only=True, role="target", visibility="public", depends_on=[])
        self.batch = {"desk": "collatz", "tasks": [self.t]}
        self.contract = contract("collatz")
        self.rows = []
        self.leak = self.hide_board = False
        self.calls = []
        self.out = self.root / "routing.json"
        self.policy = {"policy_version": "v3.2"}
        self.health = {"status": "ok", "site_revision": self.contract["contract_revision"]}

    def respond(self, method, path):
        self.assertEqual(method, "GET")
        self.calls.append(path)
        url = urlsplit(path)
        q = parse_qs(url.query)
        if url.path == "/health":
            data = self.health
        elif url.path == "/api/v1/policy":
            data = self.policy
        elif url.path.startswith("/api/v1/desks/"):
            data = dict(slug=url.path.split("/")[-1], visibility="public", origin="dynamic")
        elif url.path == "/api/v1/tasks":
            rows = [r for r in self.rows if r["desk"] == q["desk"][0]]
            if not self.leak and q.get("exclude_challenges") == ["1"]:
                rows = [r for r in rows if not r["challenge_only"]]
            data = dict(total=len(rows), tasks=rows)
        elif url.path.startswith("/api/v1/tasks/"):
            data = next(r for r in self.rows if r["id"] == url.path.split("/")[-1])
        elif url.path.endswith("/api/task-page"):
            self.assertEqual(q["state"], ["target"])
            data = {"gaps": [] if self.hide_board else [r for r in self.rows if r["id"] == q["focus"][0]]}
        else:
            self.fail(path)
        return 200, json.dumps(data)

    def run_command(self, mode="--first"):
        for name, data in (("contract", self.contract), ("batch", self.batch)):
            (self.root / name).write_text(json.dumps(data), encoding="utf-8")
        args = ["routing", "--desk", "collatz", mode, str(self.root / "batch"),
                "--contract", str(self.root / "contract"), "--collector", "Coordinator",
                "--out", str(self.out)]
        with patch.object(desk_api, "call", side_effect=self.respond), contextlib.redirect_stderr(io.StringIO()):
            return desk_api.main(args)

    def publish(self, **fields):
        row = dict(self.t, origin="dynamic", status="open", visibility="public",
                   statement_sha256=gate.raw_hash(self.t["statement"].encode()))
        row.update(fields)
        self.rows.append(row)
        return row


class RoutingReads(CommandCase):
    def test_empty_and_ordinary_only_desks_get_observations_without_a_claim(self):
        for expected in ("EMPTY_DESK", "NO_VISIBLE_CHALLENGE"):
            self.assertEqual(self.run_command(), 0)
            doc = gate.load(self.out)
            self.assertEqual(doc["observation"], expected)
            self.assertEqual(doc["request_sha256"], gate.digest(self.batch))
            self.assertEqual(doc["mode"], "first")
            self.assertFalse(doc["claim_checked"])
            self.assertEqual(doc["track_b_routing"], "UNKNOWN")
            self.out = self.root / "second.json"
            self.rows.append(dict(self.t, id="L-collatz-old", role="lemma", challenge_only=False))

    def test_readback_checks_each_exact_id_and_server_side_filter(self):
        self.publish()
        self.assertEqual(self.run_command(), 1)
        self.leak = True
        self.assertEqual(self.run_command("--verify"), 1)
        self.leak, self.hide_board = False, True
        self.assertEqual(self.run_command("--verify"), 1)
        self.assertFalse(self.out.exists())
        self.hide_board = False
        self.assertEqual(self.run_command("--verify"), 0)
        self.assertIn("/api/v1/tasks/L-collatz-main", self.calls)
        self.assertTrue(any("exclude_challenges=1" in path for path in self.calls))
        doc = gate.load(self.out)
        self.assertFalse(doc["claim_checked"])
        self.assertEqual(doc["site_revision"], self.health["site_revision"])
        receipt = doc["readback"]
        self.assertEqual((receipt["mixed_count"], receipt["ordinary_count"]), (1, 0))
        target = receipt["targets"][self.t["id"]]
        self.assertTrue(target["in_mixed"] and target["on_board"] and target["challenge_only"])
        self.assertFalse(target["in_ordinary"])
        self.assertNotIn("statement", target)

    def test_cross_desk_control_needs_explicit_same_deployment_scope_and_live_checks(self):
        self.publish(desk="other", id="L-other-public")
        self.contract["control"] = {"desk": "other", "id": "L-other-public", "revision": "c" * 40}
        self.assertEqual(self.run_command(), 1)
        self.contract["control"]["revision"] = self.contract["contract_revision"]
        self.leak = True
        self.assertEqual(self.run_command(), 1)
        self.assertFalse(self.out.exists())
        self.leak = False
        self.assertEqual(self.run_command(), 0)
        self.assertIn("/api/v1/desks/other", self.calls)
        self.assertEqual(gate.load(self.out)["control_readback"]["desk"], "other")

    def test_incomplete_or_unattested_data_never_writes_evidence(self):
        original = self.contract
        for change in ({"desk": "other"}, {"policy_version": "old"}, {"capabilities": {}},
                       {"base": "https://another.invalid"}, {"checked_at": "2000-01-01T00:00:00Z"},
                       {"token": "must never be included"}):
            self.contract = {**original, **change}
            self.assertEqual(self.run_command(), 1)
        self.contract = original
        self.rows = [{"id": "L-collatz-unknown", "desk": "collatz", "role": "lemma"}]
        self.assertEqual(self.run_command(), 1)
        self.assertFalse(self.out.exists())

    def test_live_contract_drift_and_bad_flags_prevent_first_release(self):
        self.health["site_revision"] = "c" * 40
        self.assertEqual(self.run_command(), 1)
        self.health["site_revision"] = self.contract["contract_revision"]
        self.policy["challenge_routing"] = {"contract_revision": "a" * 40}
        self.assertEqual(self.run_command(), 1)
        self.policy.pop("challenge_routing")
        for flag in (None, False, "true", 1):
            self.t["challenge_only"] = flag
            self.assertEqual(self.run_command(), 1)
        self.assertFalse(self.out.exists())


class ReleasePath(CommandCase):
    def setUp(self):
        super().setUp()
        self.release = samples.Release()
        self.release.setUp()
        self.addCleanup(self.release.doCleanups)
        self.review, self.batch, self.gates = self.release.fixture("target", "collatz")
        self.t = self.batch["tasks"][0]
        self.contract["base"] = samples.BASE
        os.environ.update(GOLDBACH_BASE=samples.BASE, GOLDBACH_RELEASE_REVIEW=str(self.release.file))
        self.approval = self.root / "approval.json"

    def attach(self, mode="--first", **overrides):
        self.assertEqual(self.run_command(mode), 0)
        decision = dict(reviewer="Reviewer", checked_at=utc(), status="PASS", judgment="offline review",
                        observation_sha256=gate.digest(gate.load(self.out)), request_sha256=gate.digest(self.batch))
        samples.write(self.approval, {**decision, **overrides})
        gate.bind_routing(self.review, self.batch, self.out, self.approval)
        self.release.save(self.review, self.batch)

    def test_reviewed_first_preview_then_commit_needs_exact_dry_run(self):
        self.attach()
        gate.enforce(self.batch, samples.BASE, False)
        gate.enforce(self.batch, samples.BASE, True)
        receipt = self.release.root / "preview.json"
        response = gate.load(receipt)
        response["tasks"][0]["challenge_only"] = False
        samples.write(receipt, response)
        self.gates["preview"]["evidence"] = [self.release.ref(receipt)]
        self.release.save(self.review, self.batch)
        with self.assertRaisesRegex(ValueError, "challenge_only"):
            gate.enforce(self.batch, samples.BASE, True)

    def test_ordinary_only_desk_template_preview_commit_and_tampered_evidence(self):
        self.rows = [dict(self.t, id="L-collatz-existing", role="lemma", challenge_only=False)]
        self.attach()
        script = [sys.executable, "-B", "-X", "utf8", gate.__file__]
        args = [str(self.release.payload), "--base", samples.BASE]
        template = subprocess.check_output([*script, "template", *args, "--routing", str(self.out),
                                            "--approval", str(self.approval)])
        bound = json.loads(template)["tasks"][self.t["id"]]["gates"]
        self.assertEqual(bound["track_b_routing"], self.gates["track_b_routing"])
        self.assertEqual(bound["authorization"]["status"], "UNKNOWN")
        for mode in ("preview", "commit"):
            result = subprocess.check_output([*script, mode, *args, "--review", str(self.release.file)])
            self.assertEqual(json.loads(result)["status"], "PASS")
        obs = gate.load(self.out)
        obs["coverage"]["complete"] = False
        samples.write(self.out, obs)
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            gate.enforce(self.batch, samples.BASE, True)

    def test_health_timeout_before_send_leaves_no_reservation(self):
        self.attach()
        with patch("urllib.request.urlopen", side_effect=TimeoutError("unavailable")) as send:
            code, error = desk_api.call("POST", "/api/v1/tasks", self.batch, tok="fixture")
            self.assertEqual(code, -1)
            self.assertIn("deployment", error)
            self.assertEqual(send.call_args.args[0].get_method(), "GET")
        gate.enforce(self.batch, samples.BASE, True)

    def test_collector_cannot_sign_for_reviewer_or_swap_in_an_earlier_decision(self):
        for i, changed in enumerate(({"reviewer": " @coordinator"}, {"reviewer": "SyntheticAuthor"},
                                     {"request_sha256": "0" * 64}, {"observation_sha256": "1" * 64},
                                     {"checked_at": "2001-01-01T00:00:00Z"})):
            with self.subTest(changed=changed):
                self.out = self.root / f"observation-{i}.json"
                self.attach(**changed)
                with self.assertRaisesRegex(ValueError, "track_b_routing"):
                    gate.enforce(self.batch, samples.BASE, False)

    def test_publisher_only_reserves_after_commit_not_preview_or_gate_failure(self):
        self.attach()
        client = samples.publisher.Client(samples.BASE, token="fixture")
        with patch.object(client.opener, "open", return_value=samples.Response(
                (self.release.root / "preview.json").read_bytes())):
            client.request("tasks?dry_run=1", self.batch)
        gate.enforce(self.batch, samples.BASE, False)
        health = samples.Response(json.dumps(self.health).encode())
        with patch.object(client.opener, "open", side_effect=[health, TimeoutError("lost receipt")]):
            with self.assertRaises(TimeoutError):
                client.request("tasks", self.batch)
        with patch("urllib.request.urlopen", side_effect=AssertionError("unexpected HTTP")):
            code, reason = desk_api.call("POST", "/api/v1/tasks", self.batch, tok="fixture")
            self.assertEqual(code, -1)
            self.assertIn("readback pending", reason)
        _, ordinary, _ = self.release.fixture(desk="collatz")
        gate.enforce(ordinary, samples.BASE, True)
        self.publish()
        self.batch["tasks"][0]["id"] = "L-collatz-wrong"
        self.publish()
        self.out = self.root / "unrelated.json"
        self.assertEqual(self.run_command("--verify"), 1)
        self.assertFalse(self.out.exists())

    def test_deployment_change_between_review_and_commit_blocks_before_post(self):
        self.attach()
        def changed(req, **kw):
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(req.full_url, samples.BASE + "/health")
            self.assertFalse(req.has_header("Authorization"))
            return samples.Response(json.dumps({"status": "ok", "site_revision": "f" * 40}).encode())
        with patch("urllib.request.urlopen", side_effect=changed):
            code, error = desk_api.call("POST", "/api/v1/tasks", self.batch, tok="fixture")
            self.assertEqual(code, -1)
            self.assertIn("deployment", error)
        client = samples.publisher.Client(samples.BASE, token="fixture")
        with patch.object(client.opener, "open", side_effect=changed):
            with self.assertRaisesRegex(samples.publisher.PublishError, "deployment"):
                client.request("tasks", self.batch)
        gate.enforce(self.batch, samples.BASE, False)

    def test_first_commit_blocks_both_clients_until_exact_saved_readback(self):
        self.attach()
        gate.enforce(self.batch, samples.BASE, True)  # offline checks never reserve a desk
        response = samples.Response(b'{"status":"checking","job_id":"fixture"}')
        health = samples.Response(json.dumps(self.health).encode())
        with patch("urllib.request.urlopen", side_effect=[health, response]) as send:
            self.assertEqual(desk_api.call("POST", "/api/v1/tasks", self.batch, tok="fixture")[0], 200)
            self.assertEqual([c.args[0].get_method() for c in send.call_args_list], ["GET", "POST"])
        client = samples.publisher.Client(samples.BASE, token="fixture")
        with patch.object(client.opener, "open", side_effect=AssertionError("unexpected HTTP")):
            with self.assertRaisesRegex(samples.publisher.PublishError, "readback pending"):
                client.request("tasks", self.batch)
        self.publish()
        self.out = self.root / "post.json"
        self.leak = True
        self.assertEqual(self.run_command("--verify"), 1)
        with self.assertRaisesRegex(ValueError, "readback pending"):
            gate.enforce(self.batch, samples.BASE, False)
        self.leak = False
        self.assertEqual(self.run_command("--verify"), 0)
        self.assertIn(self.t["id"], gate.load(self.out)["readback"]["targets"])
        with self.assertRaisesRegex(ValueError, "already verified"):
            gate.enforce(self.batch, samples.BASE, False)
        # Reuse the readback for a different, freshly reviewed request.
        self.review, self.batch, self.gates = self.release.fixture("target", "collatz", suffix="next")
        decision = dict(reviewer="Reviewer", checked_at=utc(), status="PASS", judgment="next release",
                        observation_sha256=gate.digest(gate.load(self.out)), request_sha256=gate.digest(self.batch))
        samples.write(self.approval, decision)
        gate.bind_routing(self.review, self.batch, self.out, self.approval)
        self.release.save(self.review, self.batch)
        gate.enforce(self.batch, samples.BASE, True)

    def test_cannot_fall_back_to_old_flags_with_unknown_automated_evidence(self):
        self.attach()
        original = self.review["tasks"][self.t["id"]]["gates"]["track_b_routing"]
        original["routing"] = dict(desk="collatz", cohort="dynamic", contract_revision="b" * 40,
                                   **dict.fromkeys(gate.ROUTING_CHECKS, "PASS"))
        self.release.save(self.review, self.batch)
        with self.assertRaisesRegex(ValueError, "track_b_routing"):
            gate.enforce(self.batch, samples.BASE, True)

    def test_legacy_observation_alone_or_an_unrelated_report_cannot_certify_routing(self):
        check = self.gates["track_b_routing"]
        observation = self.release.root / "visible.json"
        samples.write(observation, dict(observation="VISIBLE_CHALLENGES", desk="collatz",
                                        visible_challenge_ids=["L-collatz-old"], track_b_routing="UNKNOWN"))
        check["evidence"] = [self.release.ref(observation), self.release.ref(self.release.note)]
        self.release.save(self.review, self.batch)
        with self.assertRaisesRegex(ValueError, "track_b_routing"):
            gate.enforce(self.batch, samples.BASE, False)
        check["evidence"] = [self.release.ref(self.release.note)]
        self.release.save(self.review, self.batch)
        with self.assertRaisesRegex(ValueError, "track_b_routing"):
            gate.enforce(self.batch, samples.BASE, False)

    def test_archived_manual_review_without_same_desk_observation_cannot_send(self):
        check = self.gates["track_b_routing"]
        source, report = self.release.root / "contract.json", self.release.root / "reviewer.txt"
        sha = self.release.ref(source)["sha256"]
        report.write_text(f"SyntheticReviewer collatz {sha}", encoding="utf-8")
        check["evidence"] = [self.release.ref(source), self.release.ref(report)]
        self.release.save(self.review, self.batch)
        self.assertEqual(gate.issues(self.batch, samples.BASE, True, now=samples.NOW,
                                     all_desks=True, historical=True), {})
        self.assertIn("track_b_routing", str(gate.issues(self.batch, samples.BASE, True, all_desks=True)))
        client = samples.publisher.Client(samples.BASE, token="fixture")
        with patch("urllib.request.urlopen", side_effect=AssertionError("unexpected HTTP")), \
                patch.object(client.opener, "open", side_effect=AssertionError("unexpected HTTP")):
            for preview in (True, False):
                with self.assertRaisesRegex(ValueError, "track_b_routing"):
                    gate.enforce(self.batch, samples.BASE, not preview)
                code, error = desk_api.call("POST", "/api/v1/tasks", self.batch, dry_run=preview, tok="fixture")
                self.assertEqual(code, -1)
                self.assertIn("track_b_routing", error)
                with self.assertRaisesRegex(samples.publisher.PublishError, "track_b_routing"):
                    client.request("tasks?dry_run=1" if preview else "tasks", self.batch)

    def test_established_manual_review_still_rechecks_deployment(self):
        client = samples.publisher.Client(samples.BASE, token="fixture")
        wrong = samples.Response(json.dumps({"status": "ok", "site_revision": "a" * 40}).encode())
        with patch.object(client.opener, "open", return_value=wrong) as send:
            with self.assertRaisesRegex(samples.publisher.PublishError, "deployment"):
                client.request("tasks", self.batch)
            self.assertEqual(send.call_args.args[0].get_method(), "GET")
