# goldbach-proofs-cli

Zero-dependency Python CLI for Goldbach Desk (`goldbach.py` refactored) and direct `.tar.gz` / `.zip` / folder `submit-gap` proof submissions.

Run directly with your system `python` (Python 3.10+)—no `pip install` or `venv` required:

```bash
git clone https://github.com/CGandGameEngineLearner/goldbach-proofs-cli.git
python goldbach-proofs-cli/goldbach_cli.py --help
```

## Highlights

- **Desk workflow (`tools/cli/` refactored)**: `auth`, `tasks`, `prepare`, `claim`, `report`, `submit`, `status`, `release`, `models`, `review`, `reviews`, `workbench`, `catalogue-status`.
- **Direct gap/archive submission (`submit-gap`)**: Submit `.tar.gz` / `.tgz` / `.zip` archives or proof folders directly with full DAG reachability/cycle preflight, `--dry-run`, `--status`, Desk `submit-direct` (`GBDL v1/v2`), or `--v3-token`.

See [.agents/skills/goldbach-cli/SKILL.md](.agents/skills/goldbach-cli/SKILL.md) for the agent skill specification.
