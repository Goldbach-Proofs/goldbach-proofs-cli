# First run on a new machine

## 1. Select the client and supply the settings for this command

| Variable | Needed for |
|---|---|
| `GOLDBACH_BASE` | `desk_api.py`, HTTP probes and preflight. Set the exact approved HTTPS host and deployment prefix. |
| `GOLDBACH_TOKEN` | Authenticated identity checks and approved writes. Use a process environment only. |
| `GOLDBACH_LEAN_REPO` | The locked Lean project with a built Mathlib. |
| `GOLDBACH_LEAN` | Optional Lean executable. Defaults to `lean`. |
| `GOLDBACH_PROBE_TASK` | Optional. Enables real PATCH probes before `desk_api.py` writes including previews. Only set for an explicitly approved owned task. |

`publish_tasks.py` uses a built-in production host or the global
`--staging` option and does not use `GOLDBACH_BASE`. Its `validate` command is
offline. For the credential and probe rules see [authentication](auth-and-secrets.md).

## 2. Verify with the preflight

```
python scripts/preflight.py            # no writes, no token probe
python scripts/preflight.py --probe    # includes an authorized PATCH probe
```

It prints one line per check: base URL set, desk reachable, corpus size,
token candidates found, Lean executable, Lean project, `LEAN_PATH` entries and
which of them are missing. Exit code 0 means the machine is ready for a
read-only round; a missing token is reported but does not fail a read-only
round.

For an authenticated read-only scope check, use the correct site's
`publish_tasks.py whoami`. Preflight exit 0 for a public read does not certify
write scope or Lean compatibility. Both task clients require the
[version-bound review](difficulty-and-review-guide.md#43-发布) at
`GOLDBACH_RELEASE_REVIEW` for task preview and submission. Offline scoring,
template generation, public reads and local checks need no credential.

## 3. If something is missing

- **Base URL unknown.** Ask the desk owner. Do not guess, and do not reuse a
  host from a public issue or a comment.
- **Missing credential or unsuccessful probe.** Keep public reads separate.
  Check the selected site, task and current scope before requesting a replacement.
- **`lean` not found.** Set `GOLDBACH_LEAN` to the full path of the binary, or
  put the toolchain on `PATH`. A Lean project needs `lake exe cache get` (or an
  equivalent) before Mathlib is built; without a built `.lake`, elaboration
  fails with `unknown module prefix 'Mathlib'`.
- **`GOLDBACH_LEAN_REPO` has no built Mathlib.** `scripts/lean_elab.py --probe`
  marks every missing `LEAN_PATH` entry. See `references/lean-local-setup.md`.

## 4. What must never leave this machine

- The token value: never printed, never written into a script, a log, a JSON
  dump, a report, a comment or a commit. Report a SHA-256 prefix and a length
  instead — `scripts/desk_auth.py` already does this.
- The desk base URL, if the desk is private. Treat it as configuration, not as
  content.
- Anything from another session's working directory. If a Lean checkout or a
  round directory is shared with another agent, read from it and do not write
  into it.

## 5. Sharing this package further

Before passing it on, re-run the check in step 2 on the machine that will
receive it, and remember that the ZIP contains no secrets — the receiver needs
the base URL and a token from the desk owner out of band.
