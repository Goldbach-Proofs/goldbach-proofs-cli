# -*- coding: utf-8 -*-
"""Thin client for the research-desk HTTP contract this skill has verified.

Standard library only. Without a configured probe, credential selection uses
read-only whoami. GOLDBACH_PROBE_TASK opts into a real PATCH of an approved
owned task, including before preview. Use --help without any HTTP request.

The contract encoded here — which endpoints exist, which fields are frozen,
which writes are silently ignored — is documented in
references/desk-api-contract.md.  Read that file before relying on a field.

Configuration comes from the environment (see references/first-run-setup.md):
GOLDBACH_BASE is required and has no default; a token is needed only for the
four write subcommands.

Subcommands (all print to stdout):
  routes                          GET  /api/v1/routes
  tasks [--status S] [--limit N]  GET  /api/v1/tasks   (paginated, prints one JSON object)
  search <kw> [--status S]        GET  /api/v1/tasks?q=<kw>  (one compact line per hit)
  task <id>                       GET  /api/v1/tasks/<id>
  auth <id>                       GET  /api/task?lemma=<id>   (main desk only)
  catalogue [--desk D] [--full] [--proved]
                                  GET  /api/catalogue-status?view=compact
  job <job_id>                    GET  /api/v1/jobs/<job_id>
  post <body.json> [--commit]     POST /api/v1/tasks  (dry run unless --commit)
  patch <id> <body.json>          PATCH /api/v1/tasks/<id>
  close <id> <reason>             POST /api/v1/tasks/<id>/close
  route <body.json>               POST /api/v1/routes  (same id overwrites)

Reads are public and need no token; only the four write subcommands do, and
each of those resolves a write-capable token through desk_auth first.

Exit code 0 on HTTP 2xx (receipt only), 1 on failure, 2 on usage errors.
For tasks, stdout contains JSON and stderr contains the completeness report.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.dont_write_bytecode = True          # keep the skill directory clean
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import desk_auth  # noqa: E402
from desk_response import read_text  # noqa: E402
import mols_release_gate as release_gate  # noqa: E402


def token():
    """A write-capable token.  Reads do not need one: every read endpoint on
    this desk answers without an Authorization header."""
    return desk_auth.get_token(verbose=False) or ""


def call(method, path, body=None, dry_run=False, retries=4, tok=None):
    """Return (http_status, response_text). Only GET may retry.

    `tok=None` resolves a write-capable token.  `tok=""` sends no Authorization
    header at all, which is correct for every read endpoint and much faster.
    """
    is_task, query_preview = release_gate.request_path(path)
    method = method.upper()
    if method == "POST" and is_task:
        try:
            release_gate.enforce(body, desk_auth.require_base(), not (dry_run or query_preview))
        except ValueError as err:
            return -1, str(err)
    url = desk_auth.require_base() + path
    if dry_run:
        url += ("&" if "?" in url else "?") + "dry_run=1"
    data = None
    headers = {"Accept": "application/json", "User-Agent": "goldbach-research-loop"}
    if method == "GET":
        headers["Accept-Encoding"] = "gzip"
    if tok is None:
        tok = "" if method == "GET" else token()
    if method != "GET" and not tok:
        return -1, "No verified write credential. Check the approved probe task and GOLDBACH_TOKEN."
    if tok:
        headers["Authorization"] = "Bearer " + tok
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    delay = 4.0
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                raw = read_text(r)
                if method == "POST" and is_task and 200 <= r.status < 300:
                    try:
                        doc = json.loads(raw, object_pairs_hook=release_gate.unique)
                        if release_gate.rejected(doc):
                            raise ValueError("invalid task receipt")
                        if doc.get("job_id"):
                            print("Receipt only. Poll the original job:", doc["job_id"], file=sys.stderr)
                        elif dry_run or query_preview:
                            release_gate.exact_preview(release_gate.split(body)[1], doc)
                        elif doc.get("dry_run") is True:
                            raise ValueError("unexpected preview response to commit")
                    except ValueError as exc:
                        print("Check the original receipt before proceeding:", exc, file=sys.stderr)
                        return -1, raw
                return r.status, raw
        except urllib.error.HTTPError as e:
            payload = read_text(e)
            if e.code in (429, 502, 503, 504):
                pause = desk_auth.retry_delay(e.headers, delay)
                if method == "GET" and attempt + 1 < retries:
                    time.sleep(pause)
                    delay *= 2
                    continue
                if method != "GET":
                    print("Write not retried. Check job and IDs first. Wait at least %.0fs before resubmission."
                          % max(300, pause), file=sys.stderr)
            return e.code, payload
        except Exception as e:        # noqa: BLE001
            return -1, repr(e)
    return -1, "retries exhausted"


def unwrap(d, keys=("tasks", "items", "data", "results")):
    """The desk sometimes answers with a bare list and sometimes with a wrapper."""
    if isinstance(d, list):
        return d
    if isinstance(d, dict) and not d.get("error") and d.get("ok") is not False:
        for k in keys:
            if isinstance(d.get(k), list):
                return d[k]
    return None


PAGE = 200          # the v1 endpoint caps a page at 200 rows; more is ignored


def fetch_all_tasks(status=None, limit=PAGE, attempts=5, query=None):
    """Page through /api/v1/tasks and return (rows_by_id, report).

    `status` must be given explicitly for anything other than open, because the
    default filter is open-only; `all` disables the filter.  An unknown status
    word answers 200 with an empty list, so a typo looks like an empty desk —
    the report therefore always echoes the filter it used.

    The report says whether the corpus is complete. A page that fails is
    retried with backoff; if it keeps failing the walk stops and the report
    records the shortfall, because a silently truncated corpus is the exact
    failure this function exists to prevent — a collision check run against
    100 of 1000 tasks looks clean and is not.
    """
    out, off = {}, 0
    total = None
    shortfalls = []
    if status not in (None, "all", "open", "proved", "closed", "refuted"):
        shortfalls.append("unrecognized status filter")
    while True:
        q = "/api/v1/tasks?limit=%d&offset=%d" % (limit, off)
        if status:
            q += "&status=" + urllib.parse.quote(status)
        if query:
            q += "&q=" + urllib.parse.quote(query)
        code, txt = None, ""
        for i in range(attempts):
            code, txt = call("GET", q, tok="")
            if code in (200, 429, 502, 503, 504):
                break
            if i + 1 < attempts:
                time.sleep(3 + 4 * i)
        if code != 200:
            shortfalls.append("offset %d: HTTP %s after %d attempts"
                              % (off, code, i + 1))
            break
        try:
            page = json.loads(txt)
        except Exception as e:         # noqa: BLE001
            shortfalls.append("offset %d: unparsable body (%r)" % (off, e))
            break
        if not isinstance(page, dict) or "total" not in page:
            shortfalls.append("offset %d: missing total, coverage unverified" % off)
        elif page.get("offset", off) != off:
            shortfalls.append("offset %d: unexpected page offset" % off)
            break
        else:
            size = page["total"]
            if type(size) is not int or size < 0 or (total is not None and size != total):
                shortfalls.append("offset %d: invalid or changing total" % off)
                break
            total = size
        lst = unwrap(page)
        if lst is None:
            shortfalls.append("offset %d: missing task array or error response" % off)
            break
        if not lst:
            break
        for t in lst:
            tid = (t.get("id") or t.get("task_id")) if isinstance(t, dict) else None
            if not isinstance(tid, str) or not tid or tid in out:
                shortfalls.append("offset %d: invalid or repeated task id" % off)
                break
            out[tid] = t
        if shortfalls:
            break
        off += len(lst)
        if off == total or len(lst) < limit or (total is not None and off > total):
            break
    if total is not None and len(out) != total:
        shortfalls.append("unique task count differs from total")
    report = {
        "status_filter": status,
        "query": query,
        "collected": len(out),
        "api_total": total,
        "shortfalls": shortfalls,
        "complete": not shortfalls and total is not None and len(out) == total,
    }
    return out, report


def _load(path):
    with open(path, encoding="utf-8-sig") as fh:
        return json.load(fh, object_pairs_hook=release_gate.unique)


def _emit(code, txt):
    try:
        obj = json.loads(txt)
        print(json.dumps(obj, ensure_ascii=False, indent=1))
    except Exception:                 # noqa: BLE001
        print(txt)
    return 0 if 200 <= code < 300 else 1


def _snippet(t, width=90):
    ps = t.get("plain_statement")
    s = ""
    if isinstance(ps, dict):
        s = ps.get("zh") or ps.get("en") or ""
    elif isinstance(ps, str):
        s = ps
    if not s:
        s = t.get("statement") or ""
    s = " ".join(s.split())
    return s[:width] + ("..." if len(s) > width else "")


def _print_compact(rows):
    for tid in sorted(rows):
        t = rows[tid]
        print("  %-56s %-8s desk=%-18s route=%s"
              % (tid, t.get("status"), t.get("desk"), t.get("route_id")))
        snip = _snippet(t)
        if snip:
            print("      %s" % snip)


def catalogue_path(desk):
    """The main desk is served at the base path; every other desk sits under
    /problems/<desk>/."""
    if not desk:
        return "/api/catalogue-status?view=compact"
    return ("/problems/%s/api/catalogue-status?view=compact"
            % urllib.parse.quote(desk))


def _catalogue_summary(d, desk, show_proved=False):
    print("desk: %s" % (desk or "(main)"))
    print("catalogue_revision: %s" % d.get("catalogue_revision"))
    sha = d.get("manifest_sha256") or ""
    print("manifest_sha256: %s" % (sha[:16] + "..." if sha else "(none)"))
    man = d.get("manifest")
    prv = d.get("proved")
    print("manifest rows: %s" % (len(man) if isinstance(man, list) else "?"))
    print("proved indices: %s  (indices into manifest; those tasks carry "
          "status=proved)" % (len(prv) if isinstance(prv, list) else "?"))
    if show_proved and isinstance(man, list) and isinstance(prv, list):
        for i in [x for x in prv if isinstance(x, int) and 0 <= x < len(man)][:20]:
            row = man[i]
            print("    %s" % (row[0] if isinstance(row, list) and row else row))
        if len(prv) > 20:
            print("    ... +%d more" % (len(prv) - 20))
    asg = (d.get("desk") or {}).get("assignments")
    if isinstance(asg, dict):
        hist = {}
        for v in asg.values():
            k = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            hist[k] = hist.get(k, 0) + 1
        print("assignments: %d  %s" % (len(asg), json.dumps(hist, ensure_ascii=False)))
        for tid in sorted(asg)[:20]:
            print("    %-56s %s" % (tid, asg[tid]))
        if len(asg) > 20:
            print("    ... +%d more" % (len(asg) - 20))
    else:
        print("assignments: (not present in this response)")
    print("<!-- the second column of a manifest row is a flag of unverified "
          "meaning; do not build logic on it -->")


def main(argv):
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    if not argv:
        print(__doc__)
        return 1
    cmd, rest = argv[0], argv[1:]
    required = {"task": 1, "auth": 1, "job": 1, "route": 1, "patch": 2,
                "close": 2, "post": 1, "search": 1}.get(cmd, 0)
    if len(rest) < required or any(not s or s.startswith("--") for s in rest[:required]):
        print("usage: missing argument for %s (see --help)" % cmd, file=sys.stderr)
        return 2
    for flag in ("--limit", "--status", "--desk"):
        if flag not in rest:
            continue
        index = rest.index(flag) + 1
        if index >= len(rest) or rest[index].startswith("--"):
            print("missing value for %s" % flag, file=sys.stderr)
            return 2
        if flag == "--limit" and (not rest[index].isdecimal() or len(rest[index]) > 3
                                  or not 1 <= int(rest[index]) <= PAGE):
            print("expected --limit 1..%d" % PAGE, file=sys.stderr)
            return 2

    if cmd == "routes":
        return _emit(*call("GET", "/api/v1/routes", tok=""))

    if cmd == "tasks":
        status = None
        limit = PAGE
        if "--status" in rest:
            status = rest[rest.index("--status") + 1]
        if "--limit" in rest:
            limit = int(rest[rest.index("--limit") + 1])
        rows, report = fetch_all_tasks(status, limit)
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        print("<!-- %d unique task(s); filter=%s; api_total=%s; complete=%s; "
              "shortfalls=%s -->"
              % (report["collected"], report["status_filter"], report["api_total"],
                 report["complete"], report["shortfalls"]), file=sys.stderr)
        if not report["complete"]:
            print("<!-- WARNING: this corpus is INCOMPLETE. A collision check "
                  "against it will miss tasks and look clean. -->", file=sys.stderr)
            return 1
        return 0

    if cmd == "search":
        if not rest or rest[0].startswith("--"):
            print("usage: search <keyword> [--status S] [--limit N]")
            return 1
        kw = rest[0]
        status = "all"
        limit = PAGE
        if "--status" in rest:
            status = rest[rest.index("--status") + 1]
        if "--limit" in rest:
            limit = int(rest[rest.index("--limit") + 1])
        rows, report = fetch_all_tasks(status, limit, query=kw)
        print("query=%r filter=%s hits=%d api_total=%s complete=%s"
              % (kw, status, report["collected"], report["api_total"],
                 report["complete"]))
        _print_compact(rows)
        print("<!-- short tokens match task ids too; read the statement before "
              "believing a hit -->")
        if not report["complete"]:
            print("<!-- WARNING: incomplete walk, %s -->" % report["shortfalls"])
            return 1
        return 0

    if cmd == "task":
        return _emit(*call("GET", "/api/v1/tasks/" + urllib.parse.quote(rest[0]),
                           tok=""))

    if cmd == "auth":
        print("<!-- /api/task resolves main-desk tasks only; other desks "
              "answer 404. Use `task <id>` for the full record. -->")
        return _emit(*call("GET", "/api/task?lemma=" + urllib.parse.quote(rest[0]),
                           tok=""))

    if cmd == "catalogue":
        desk = None
        if "--desk" in rest:
            desk = rest[rest.index("--desk") + 1]
        code, txt = call("GET", catalogue_path(desk), tok="")
        if code != 200:
            return _emit(code, txt)
        if "--full" in rest:
            return _emit(code, txt)
        try:
            d = json.loads(txt)
        except Exception:             # noqa: BLE001
            return _emit(code, txt)
        _catalogue_summary(d, desk, show_proved="--proved" in rest)
        return 0

    if cmd == "job":
        return _emit(*call("GET", "/api/v1/jobs/" + urllib.parse.quote(rest[0]),
                           tok=""))

    if cmd == "post":
        commit = "--commit" in rest
        try:
            body = _load(rest[0])
        except (OSError, ValueError) as err:
            print('Invalid task request: ' + str(err), file=sys.stderr)
            return 1
        return _emit(*call("POST", "/api/v1/tasks", body, dry_run=not commit))

    if cmd == "patch":
        return _emit(*call("PATCH", "/api/v1/tasks/" + urllib.parse.quote(rest[0]),
                           _load(rest[1])))

    if cmd == "close":
        return _emit(*call("POST",
                           "/api/v1/tasks/" + urllib.parse.quote(rest[0]) + "/close",
                           {"reason": rest[1]}))

    if cmd == "route":
        return _emit(*call("POST", "/api/v1/routes", _load(rest[0])))

    print("unknown subcommand: %s" % cmd)
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
