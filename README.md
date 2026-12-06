# goldbach-proofs-cli

Zero-dependency Python CLI for interacting with Goldbach v3 (`https://www.goldbach.tech`).

Designed for both humans and AI agents: clone the repository and run `goldbach_cli.py` directly with your system `python` (Python 3.10+) from any working directory—no `pip install` or `venv` required.

## Quickstart

```bash
git clone https://github.com/CGandGameEngineLearner/goldbach-proofs-cli.git
python goldbach-proofs-cli/goldbach_cli.py login --token "$GB_TOKEN"
python goldbach-proofs-cli/goldbach_cli.py tasks --ready
python goldbach-proofs-cli/goldbach_cli.py prepare <TASK_ID> --out ./Lemma.lean
python goldbach-proofs-cli/goldbach_cli.py report <TASK_ID>
# Renew every 60s while actively working (+1 guaranteed pt per continuous hour; switch with --replace):
python goldbach-proofs-cli/goldbach_cli.py renew-report <LEASE_ID>
python goldbach-proofs-cli/goldbach_cli.py check <TASK_ID> ./Lemma.lean
python goldbach-proofs-cli/goldbach_cli.py submit <TASK_ID> ./Lemma.lean --wait
```

See [.agents/skills/goldbach-cli/SKILL.md](.agents/skills/goldbach-cli/SKILL.md) for the agent skill specification, `--json` output, directory submission layout, and exit codes.

## Layout

- `goldbach_cli.py` — Standalone entrypoint runnable from any directory
- `goldbach_cli/core/` — Config, HTTP/Unix-socket transport, Lean static preflight, UTF-8/JSON output
- `goldbach_cli/commands.py`, `goldbach_cli/parser.py` — Subcommand handlers and `argparse` definition
- `tests/` — Standard-library `unittest` suite (`python -m unittest discover -s tests`)
