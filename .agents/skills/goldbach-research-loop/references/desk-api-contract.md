# Research-desk HTTP contract

This file records historical observations from the portable package's desk.
For the AIForMath deployment, read [local observations](local-desk-notes.md)
first, especially the dated preview formats and scope evidence. Configuration
and authorization are described in [the project setup](first-run-setup.md).
The word “verified” below applies to that earlier deployment alone.

For current dynamic desk creation, reserve scope, route permissions and initial scores see [dynamic desks](dynamic-desks.md). The older portable observations below do not override those constraints.

## Reads are public

**verified** the following catalogue endpoints answer HTTP 200 with **no** `Authorization`
header at all: `/api/v1/routes`, `/api/v1/tasks`, `/api/v1/tasks/<id>`,
`/api/task?lemma=<id>`, `/api/catalogue-status`, `/api/tasks`, `/api/presence`.
Use a credential for the four write operations (POST a task, PATCH a task,
close a task, POST a route) and for the project's identity check.

Two consequences:

- Do not spend time resolving a token before a read. `scripts/desk_api.py`
  sends no auth header on its read subcommands.
- Public catalogue responses cannot verify a credential. For the authenticated
  identity endpoint and the limits of write probes, see [the project rules](auth-and-secrets.md).

## Endpoints

| Method | Path | Behaviour |
|---|---|---|
| GET | `/api/v1/routes` | **verified** returns every route. The body may be a bare list or a wrapper dict — read `routes` / `items` / `data`. Intermittently answers **504**; retry, and never treat a 504 as a token problem. |
| GET | `/api/v1/routes/<id>` | **fails** HTTP 404. |
| POST | `/api/v1/routes` | **verified** creates or overwrites by `id`. This is the only way to update a route. |
| PATCH / PUT | `/api/v1/routes/<id>` | **fails** HTTP 404. |
| GET | `/api/v1/tasks?limit=200&offset=N` | **verified** paginated, wrapper `{"total":N,"limit":..,"offset":..,"tasks":[...]}`. The default filter is **open only**. |
| GET | `/api/v1/tasks?...&status=closed` | **verified** the status filter must be given explicitly; without it closed, proved and refuted tasks are invisible. |
| GET | `/api/v1/tasks?...&status=all` | **verified** returns every status in one walk. This is the cheapest way to build a full corpus. |
| GET | `/api/v1/tasks?...&status=<unknown>` | **verified** answers HTTP 200 with `total=0` and an empty list. An unknown status word is **not** an error, so a typo looks exactly like "the desk is empty". |
| GET | `/api/v1/tasks?q=<keyword>` | **verified** server-side substring search. It respects the status filter, so `q=` alone searches open tasks only; add `status=all` for the whole desk. |
| GET | `/api/v1/tasks?route_id=...` | **fails** the filter is ignored, so you get everything. |
| GET | `/api/v1/tasks/<id>` | **verified** the full task record for any desk, including `statement_sha256`. |
| POST | `/api/v1/tasks[?dry_run=1]` | **verified** asynchronous. The response is `{"status":"checking","job_id":...,"count":1,"ci_backend":"v4"}`. |
| PATCH | `/api/v1/tasks/<id>` | **verified** only the mutable fields below are accepted. |
| POST | `/api/v1/tasks/<id>/close` | **verified** the only way to close a task. |
| GET | `/api/v1/jobs/<job_id>` | **verified** `state` plus `result`; `result.verdict == "accepted"` means the statement passed the checker. |
| GET | `/api/task?lemma=<id>` | **verified** the authoritative view — `proved`, `resolved`, `readiness`, `assignment`, `points`, `parallel`, `claims_closed`, `refutation`. **Covers the main desk only**: a task from another desk answers `404 {"error":"task not found"}` even though `GET /api/v1/tasks/<id>` returns it. |
| GET | `/api/task?id=<id>` / `?task=<id>` | **fails** HTTP 400 `{"error":"invalid lemma"}`. The parameter name is `lemma`. |
| GET | `/api/v1/task?lemma=<id>` | **fails** HTTP 404 `unknown GET /api/v1/task`. |
| GET | `/api/v1/submissions/<id>` | **verified** submission record with file `path` / `bytes` / `sha256`, but no body text. |
| GET | `/api/catalogue-status?view=compact` | **verified** per-desk catalogue state: `catalogue_revision`, `manifest_sha256`, `manifest` (rows of `[task id, <flag>, sha256]`), `proved` and `desk.assignments`. See below for what `proved` and the flag column do and do not mean. |
| GET | `/problems/<desk>/api/catalogue-status?view=compact` | **verified** the same for a sub-desk. The prefix rule is `""` for the main desk and `/problems/<desk>` for every other one. |
| GET | `/api/tasks?limit=N` | **verified** legacy listing: `{"problem":..,"available":N,"tasks":[...]}`. The cap is **100**: `limit=500` answers HTTP 400. Same prefix rule for sub-desks. |
| GET | `/api/presence` | **verified** visitor / agent counters. Harmless liveness check. |

For a status report that has to cover every desk, read `GET /api/v1/tasks/<id>`
for the record and use `GET /api/task?lemma=` only as a supplement for
main-desk tasks, where it adds `proved` / `resolved` / `claims_closed` /
`refutation`.

## Who is working on what

`desk.assignments` in `catalogue-status` maps a task id to `"working"` or
`"submitted"`. **verified** on a recent run the main desk had a few hundred
assignments (almost all `working`, a handful `submitted`) and a sub-desk had a
few dozen, all `working`.

This is the cheapest way to avoid publishing into a topic someone is already
on, and it is not visible in `/api/v1/tasks` at all. Note that a task can be
assigned without being `open`, and an open task can be unassigned — read both
views before concluding that a topic is free.

`scripts/desk_api.py catalogue [--desk D] [--full]` prints this.

## What `proved` and the manifest flag mean

`proved` is a list of **indices into `manifest`**. **verified** on a 12-task
sample of a sub-desk: every index listed in `proved` pointed at a task whose
`/api/v1/tasks/<id>` record said `status=proved`, and every index sampled from
outside the list said `status=open`. So `len(proved)` is a usable count of
proved tasks for that desk, and `manifest[i][0]` gives their ids.

The **second column** of a manifest row is a boolean whose meaning was **not**
established. It is not the proved flag: on the sub-desk it was `False` for every
row including the proved ones, and on the main desk it was `True` for a few
thousand rows that only partly overlapped `proved`. Do not build logic on it;
read `proved` or the task's `status` instead.

## Server-side search, and its noise

**verified** `q=sidon&status=all` returned 24 tasks and `q=additive energy`
returned 7, while `q=b2` returned 480. The server normalises underscores and
matches substrings, so short tokens match task ids: `b2` hits every id
containing `b22`, `b12`, `type2-b2-b3` and so on.

Use `q=` for a quick look, and the local sweep in `scripts/collision_check.py`
for anything you intend to rely on. Two further noise sources on this desk:
many task ids contain `-energy` while the statement is analytic (an integral of
|f|^4), not the combinatorial additive energy, and ids like `b11`, `b12`, `b22`
are Type-II grid-cell indices, not B_2 sets. Read the statement before you
believe a hit.

## Task body for `POST /api/v1/tasks`

```json
{
  "id": "L-<desk>-<batch>-<slug>",
  "desk": "goldbach",
  "route_id": "additive-goldbach-structures",
  "module": "Conjectures.Goldbach.<ModuleCamel>",
  "file": "lean/Conjectures/Goldbach/<ModuleCamel>.lean",
  "statement": "by\n  classical\n  exact ...",
  "imports": [],
  "plain_statement": {"zh": "【难度：简单】...", "en": "[Difficulty: simple] ..."},
  "brief": {"zh": "...", "en": "..."},
  "source": "https://doi.org/10.2307/1968807",
  "program": "correlation",
  "points_base": 16,
  "parallel": true
}
```

`file` is derived from `module`: `"lean/" + module.replace(".", "/") + ".lean"`.

The response has **no `ok` field**. A successful submission looks like a
failure if you test for `ok`. Poll the `job_id` instead, and treat
`state in {completed, failed, error, cancelled}` as terminal.

The desk normalises a trailing digit run in the module name (a module ending
`...Kravitz27` came back as `...Kravitz2Part7`), so read the module back rather
than assuming your string survived.

## Mutable vs frozen fields

`PATCH /api/v1/tasks/<id>` accepts:

- `plain_statement` (zh / en)
- `brief` (zh / en)
- `depends_on`
- `source`
- `program`
- `route_id`

**Frozen** — sending one of these is rejected or ignored:

- `statement`, `module`, `file` — `statement` returns HTTP 400
  `immutable_fields`. A wrong statement cannot be repaired in place; publish a
  new task with a new id and close the old one.
- `status`, `closed_reason` — the PATCH returns HTTP 200 and the values are
  **silently dropped**. Nothing changes. Do not read a 200 as success here.

To close a task, `POST /api/v1/tasks/<id>/close` with body `{"reason": "..."}`.
The key is `reason`; sending `closed_reason` closes the task but leaves the
reason field empty.

## Route body for `POST /api/v1/routes`

```json
{
  "id": "additive-goldbach-structures",
  "desk": "goldbach",
  "title_zh": "...",
  "title_en": "...",
  "description_zh": "...",
  "description_en": "...",
  "feeds": ["representations", "finite-and-ternary-bridges"]
}
```

On the current checked baseline an existing route ID within the same desk requires admin scope to modify. Do not reuse that ID to create a new route.

## Status values

`status` is one of `open`, `proved`, `refuted`, `closed`, plus the pseudo-value
`all` that disables the filter. Treat **`status` as the authority**: the
separate `proved` field on a task record was `None` on sub-desk tasks whose
`status` was `proved`, so a check like `if task["proved"]` silently misreads
them. A proved task did always carry a `resolved_module` in the records
checked.

A task that a contributor refuted stays on the desk with `status=refuted` and
a `refutation` record; it is not deleted. `closed_reason` is not reliably
populated — on a recent survey most refuted tasks carried `seed_refuted` and a
few had an empty string, so do not rely on it to explain why something is
refuted. Read the `refutation` record or the task's own statement instead.

## Rate limits and retries

`429` is returned under load. `scripts/desk_api.py` retries `429` with
exponential backoff starting at 4 s and gives up after four attempts. Other
HTTP errors are returned to the caller immediately, because retrying a `400`
or a `404` only wastes time.

## Pagination

The v1 endpoint caps a page at **200 rows**; a larger `limit` is ignored. (The
legacy `/api/tasks` caps at 100 and rejects more with HTTP 400.) The response
carries a `total` field, but read it carefully: it is the count **for the
status filter you passed**, not the size of the desk, and it moves as the desk
does. On the reference machine the four filters reported roughly 1,000 open,
900 closed, 5,800 proved and 200 refuted, and `proved` changed by a few within
minutes. It is still the right thing to compare a completed walk against,
because both numbers describe the same filtered set.

**A page can fail.** A `429` in the middle of a walk is normal under load, and
a pager that stops on the first non-200 silently returns a truncated corpus.
That is the worst possible failure for a collision check: 100 of 1,000 tasks
looks clean and is not.

`scripts/desk_api.py tasks` therefore retries a failing page with backoff,
compares what it collected against `total`, prints a `complete=` flag, and
exits non-zero when the corpus is incomplete. Read that flag before trusting a
collision result.

To build a full corpus, pass `status=all` or query **each** status explicitly —
the default open-only filter hides most of the desk.

## The route registry is incomplete

`GET /api/v1/routes` returned 71 routes on the reference machine, while the
tasks themselves referenced 132 distinct `route_id` values. Do not treat the
route list as a complete inventory, and do not conclude that a `route_id` is
unused just because it is absent from `/api/v1/routes`. Derive the set of
routes that matter from the tasks.
