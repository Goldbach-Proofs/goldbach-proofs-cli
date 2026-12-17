# goldbach-proofs-cli

Official zero-dependency Python CLI for the Goldbach Research Platform (`https://www.goldbach.tech`): Desk workflow, direct `.tar.gz` / `.zip` / folder `submit-gap` submissions (both `prove` and `refute`), and v3 Control-Plane (`/api/v1/*`) task/route publishing & management.

Run directly with your system `python` (Python 3.10+)—no `pip install` or `venv` required:

```bash
git clone https://github.com/Goldbach-Proofs/goldbach-proofs-cli.git
python goldbach-proofs-cli/goldbach_cli.py --help
```

For a smaller task listing, run
`python goldbach_cli.py tasks --problem joshi-abc --compact` from the CLI checkout.
For the standard task fields, omit `--compact`. For full Lean statement text,
use `--full-statement`. If an older checkout prints `upgrade_required`, run
`git pull` in that checkout and retry with `--compact`.

If a large listing times out, try `python goldbach_cli.py tasks --compact --limit 3`
to request a smaller sample. For local Lean checks on Windows, see
[Mathlib cache permissions and slow first imports](.agents/skills/goldbach-research-loop/references/lean-local-setup.md#windows-cache-permissions-and-slow-first-imports).

## Highlights

- **Desk workflow & self-healing heartbeats**: `auth`, `tasks`, `prepare`, `claim`, `report` (auto-switches on `409`, supports `--watch`), `renew-report` (auto-recovers on `410` and remaps stale lease IDs), `heartbeat` (self-healing loop with optional `-- <worker cmd>`), `submit`, `status`, `release`, `models`, `review`, `reviews`, `workbench`, `catalogue-status`.
- **Direct archive / folder submission (`submit-gap`)**: Submit `.tar.gz` / `.tgz` / `.zip` archives or proof folders with size and DAG preflight, `--kind prove|refute`, `--dry-run`, `--leck` local kernel replay, and `--status`. Desk `submit-direct` uses the standard limits. With `--v3-token`, the CLI reads the authenticated bundle limits from `/api/v1/policy`.
- **Multi-platform local `leck` kernel preflight (`leck install` / `leck check`)**: Automatically downloads & SHA-256 verifies the prebuilt [`Goldbach-Proofs/leck`](https://github.com/Goldbach-Proofs/leck/releases) binary for Linux (`x86_64`), Windows (`x86_64`), or macOS (`arm64`), and runs CI-parity Lean 4 kernel replay, frozen statement matching, and axiom checks (`propext`, `Classical.choice`, `Quot.sound`) locally before uploading.
- **v3 Control-Plane publishing & admin (`v3` / `gb_cli.py`)**: Zero-PR task & research desk publishing (`v3 login`, `v3 whoami`, `v3 desk list/show/create/launch/update/visibility/verify`, `v3 task add/update/close/reopen/move/visibility/delete`, `v3 route add/delete`, `v3 submit`, `v3 check`, `v3 workers`, `v3 rankings`), replacing legacy `gb.py`.
- **Local MCP Server + Research Desk Launch Skill (`mcp` / `goldbach-mcp`)**: Pure-stdlib stdio MCP server reusing the local `publish`/`admin` bearer token so administrators and publishers can launch new research desks, routes, and initial Lean 4 tasks directly via Skill + AI + MCP.

## Local `leck` Kernel Preflight (Linux / Windows / macOS)

```bash
# 1. Auto-download & SHA-256 verify prebuilt leck + leck-worker for your OS
python goldbach_cli.py leck install

# 2. Local kernel replay + live frozen statement match + axiom audit
python goldbach_cli.py leck check lean/Conjectures/Cuts/Task<24hex>.lean --project ./lean -j 4

# 3. Run static preflight + local leck kernel check before uploading
python goldbach_cli.py submit-gap ./proof.tar.gz --dry-run --leck --project ./lean
```

## Local MCP Server for Research Desk Launch

```bash
# 1. Save your existing publish/admin bearer token once
python goldbach_cli.py v3 --url https://www.goldbach.tech login --token "$GB_TOKEN"

# 2. Register the local stdio MCP server in Claude Code / Codex / Antigravity / Cursor
python goldbach_cli.py mcp
```

See [.agents/skills/goldbach-cli/SKILL.md](.agents/skills/goldbach-cli/SKILL.md) and [.agents/skills/goldbach-desk-launch/SKILL.md](.agents/skills/goldbach-desk-launch/SKILL.md) for the agent skill specifications.

## Community research loop

The [Goldbach Research Loop skill](.agents/skills/goldbach-research-loop/SKILL.md) (v3.2) helps identify proof gaps, prepare tasks for independent review, and apply verified community results to the original problem. Its [research ruler](.agents/skills/goldbach-research-loop/references/research-ruler.md) explains how to choose the next step.

Run the skill's bundled scripts from its directory. Local paths and historical reports in the examples refer to the original research workspace. Publishing requires separate authorization and credentials.
