"""Exercise the parent separately from subproblem counts. No network."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import watch_desks as watch
import desk_api
import gzip
from io import BytesIO

from parent_target import inspect_parent
import parent_target


class ParentTests(unittest.TestCase):
    def setUp(self):
        self.target = dict(id="L-d-final", desk="d", route_id="full", statement="P",
                           role="target", visibility="public", depends_on=[], challenge_only=True)
        self.live = dict(self.target, status="open", origin="dynamic",
                         statement_sha256=sha256(b"P").hexdigest())
        self.children = [dict(id=f"L-d-{n}", desk="d", role="lemma", status="proved")
                         for n in range(11)]

    def state(self, *more):
        return inspect_parent(self.target, self.children + list(more))["state"]

    def test_no_parent_even_when_all_children_proved(self):
        self.assertEqual(self.state(), "PARENT_MISSING")
        self.assertEqual(self.state(dict(self.live, id="L-d-other", statement="Q",
                                         statement_sha256=sha256(b"Q").hexdigest())), "PARENT_MISSING")


    def test_reuse_and_resolution_need_review(self):
        self.assertEqual(self.state(self.live), "PARENT_OPEN")
        self.assertEqual(self.state(dict(self.live, id="L-d-previous")), "REVIEW_EQUIVALENT")
        self.assertEqual(self.state(self.live, dict(self.live, id="L-d-copy")), "REVIEW_EQUIVALENT")
        for status in ("proved", "refuted"):
            self.assertEqual(self.state(dict(self.live, status=status)), "REVIEW_PARENT_RESULT")
        self.assertEqual(self.state(dict(self.live, status="closed")), "PARENT_CLOSED")

    def test_drift_is_never_an_open_parent(self):
        for patch in (dict(challenge_only=False), dict(role="lemma"), dict(visibility="reserve"),
                      dict(route_id="wrong"), dict(depends_on=["L-d-3"]), dict(statement="Q"),
                      dict(statement_sha256="0" * 64), dict(desk="other"), dict(status="unknown")):
            with self.subTest(patch=patch):
                with self.assertRaises(ValueError):
                    self.state(dict(self.live, **patch))


    def test_watch_uses_complete_desk_and_pinned_task(self):
        with TemporaryDirectory() as temp:
            file = Path(temp) / "parent.json"
            file.write_text(json.dumps(dict(desk="d", tasks=[self.target])), encoding="utf8")
            cfg = dict(slug="d", parent_target=dict(path=str(file), sha256=sha256(file.read_bytes()).hexdigest()))
            children = [dict(row, statement_sha256=sha256(row["id"].encode()).hexdigest())
                        for row in self.children]
            initial = dict(tasks=watch.compact_task_map(children))

            def run(rows):
                with patch.object(watch, "http_get_json", side_effect=lambda base, path: (200, self.fixture(path))), \
                     patch.object(watch, "fetch_all_desk_tasks", return_value=(200, rows)), \
                     patch.object(watch.time, "sleep"):
                    return watch.evaluate_desk("https://example.org", cfg, initial)
            summary, _, events = run(children)
            self.assertEqual(summary["parent_target"]["state"], "PARENT_MISSING")
            self.assertEqual(events[0]["action"], "REVIEW_PARENT_ENTRY")
            summary, _, _ = run(children + [self.live])
            self.assertEqual(summary["parent_target"]["state"], "PARENT_OPEN")
            self.assertIn("lemma=L-d-final", summary["parent_target"]["entry"]["url"])
            self.assertEqual(summary["watched_routes"], [])
            for status in ("proved", "refuted"):
                terminal = dict(self.live, status=status, canonical_submission_id="sub-1",
                                resolved_sha256="a" * 64)
                initial = dict(tasks=watch.compact_task_map(children + [terminal]))
                summary, initial, events = run(children + [terminal])
                self.assertEqual(summary["parent_target"]["state"], "REVIEW_PARENT_RESULT")
                self.assertIn("INDEPENDENTLY_VERIFY_FULL_PARENT", [e["action"] for e in events])
                self.assertEqual(len(summary["pending_reintegration"]), 1)
                self.assertEqual(run(children + [terminal])[2], [])
            cfg["parent_target"]["sha256"] = "0" * 64
            with self.assertRaises(ValueError):
                run(children)


    def fixture(self, path):
        if "/api/v1/desks" in path:
            return {}
        target = dict(self.live, claims_closed=False, proved=False, resolved=False, readiness="ready")
        if "/api/task?" in path:
            return target
        if "/api/task-page" in path:
            return {"gaps": [target]}
        rows = [target] if "include_challenges=1" in path else []
        return dict(problem="d", tasks=rows, available=len(rows))

    def test_entry_detects_exposure_and_missing_or_closed_target(self):
        for fragment, invalid in [
                ("include_challenges=1", dict(problem="d", available=0, tasks=[])),
                ("include_challenges=0", dict(problem="d", available=1, tasks=[self.live])),
                ("task-page", dict(gaps=[])),
                ("task?", dict(self.live, claims_closed=True)),
                ("include_challenges=0", dict(problem="d", available=8, tasks=[]))]:
            with self.subTest(fragment=fragment), self.assertRaises(ValueError):
                parent_target.verify_entry(self.target, "https://example.org",
                                           lambda path: invalid if fragment in path else self.fixture(path))

    def test_gzip_all_status_reads(self):
        for path in ("urllib.request.urlopen", "watch_desks.OPENER.open"):
            response = BytesIO(gzip.compress(b'{"total":0,"tasks":[]}'))
            response.status = 200
            response.headers = {"Content-Encoding": "gzip"}
            with patch(path, return_value=response) as get, patch("desk_auth.require_base", return_value="https://example.org"):
                if path.startswith("urllib"):
                    status, raw = desk_api.call("GET", "/api/v1/tasks", retries=1, tok="")
                else:
                    status, raw = watch.http_get_json("https://example.org", "/api/v1/tasks", retries=1)
                self.assertEqual(get.call_args.args[0].get_header("Accept-encoding"), "gzip")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw) if isinstance(raw, str) else raw, {"total":0, "tasks":[]})


if __name__ == "__main__":
    unittest.main()

