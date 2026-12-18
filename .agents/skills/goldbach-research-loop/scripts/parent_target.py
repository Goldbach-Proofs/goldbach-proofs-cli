"""Read-only observation of a reviewed, unrestricted public parent."""
from datetime import datetime, timezone
from urllib.parse import quote

from mols_release_gate import compare_task, digest, raw_hash


def inspect_parent(expected, rows):
    """Caller supplies a complete all-status desk and the independently reviewed row."""
    if (expected.get("role") != "target" or expected.get("challenge_only") is not True
            or expected.get("visibility") != "public" or expected.get("depends_on") != []
            or not all(isinstance(expected.get(k), str) and expected[k].strip()
                       for k in ("id", "desk", "route_id", "statement"))):
        raise ValueError("expected a direct public opt-in target without branch prerequisites")
    tid = expected["id"]
    digest = raw_hash(expected["statement"].encode("utf-8"))
    tasks = {r["id"]: r for r in rows}
    if len(tasks) != len(rows) or any(r.get("desk") != expected["desk"] for r in rows):
        raise ValueError("duplicate ID or mixed desks")
    matches = [r["id"] for r in rows if r["id"] != tid and
               (r.get("statement_sha256") == digest or r.get("statement") == expected["statement"])]
    result = dict(id=tid, route_id=expected["route_id"], statement_sha256=digest,
                  state="PARENT_MISSING", platform_status=None)
    if tid in tasks:
        row = tasks[tid]
        compare_task(expected, row)
        status = row.get("status")
        if status not in ("open", "closed", "proved", "refuted") or "statement" not in row:
            raise ValueError("incomplete parent readback")
        state = {"open": "PARENT_OPEN", "closed": "PARENT_CLOSED"}.get(status, "REVIEW_PARENT_RESULT")
        result.update(state=state, platform_status=status)
    if matches:
        result.update(state="REVIEW_EQUIVALENT", other_ids=sorted(matches))
    return result


def verify_entry(expected, base, read):
    """Verify first-open public discovery without taking a lease or submitting anything."""
    tid, desk = expected["id"], expected["desk"]
    prefix = "/problems/" + quote(desk, safe="") + "/"
    key = quote(tid, safe="")
    evidence = {}

    def fetch(path):
        result = read(prefix + "api/" + path)
        evidence[path] = digest(result)
        return result

    def is_target(row):
        return (row.get("id") == tid and row.get("challenge_only") is True
                and row.get("role") == "target")

    detail = fetch("task?lemma=" + key)
    if (not is_target(detail) or detail.get("claims_closed") is not False
            or detail.get("proved") is not False or detail.get("resolved") is not False
            or detail.get("refutation") or detail.get("readiness") != "ready"
            or any(detail.get(k) != expected[k] for k in ("statement", "route_id", "depends_on"))):
        raise ValueError("direct parent detail is missing, changed or unavailable")
    page = fetch("task-page?state=target&lang=zh&limit=20&focus=" + key)
    if not any(is_target(row) for row in page.get("gaps", [])):
        raise ValueError("direct parent absent from public target board")

    for opted in (0, 1):
        seen, total = set(), None
        while True:
            path = f"tasks?limit=100&offset={len(seen)}&view=compact&include_challenges={opted}"
            data = fetch(path)
            rows, count = data.get("tasks"), data.get("available")
            if (data.get("problem") != desk or type(count) is not int or count < 0
                    or (total is not None and total != count) or not isinstance(rows, list)):
                raise ValueError("inconsistent public task list")
            total = count
            for row in rows:
                item = row.get("id")
                if not item or item in seen or (item == tid and (not opted or not is_target(row))):
                    raise ValueError("invalid listing or parent exposed in ordinary pool")
                seen.add(item)
            if len(seen) == total:
                break
            if not rows or len(seen) > total:
                raise ValueError("incomplete discovery page")
        if opted and tid not in seen:
            raise ValueError("direct parent missing from opt-in pool")
    return dict(url=base.rstrip("/") + prefix + "?lang=zh&lemma=" + key + "#roadmap",
                checked_utc=datetime.now(timezone.utc).isoformat(), response_hashes=evidence)

