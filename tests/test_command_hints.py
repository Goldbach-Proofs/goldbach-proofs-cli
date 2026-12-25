"""Follow-up commands should work from the proof checkout without a bundled CLI."""

import hashlib
import io
import json
import os
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import catalogue, config, entrypoint, lean_guard, models, submissions


class CommandHintTests(unittest.TestCase):
    def test_separate_script_and_proof_checkouts(self):
        script = Path("CLI user's $workspace") / "goldbach_cli.py"
        with patch.object(sys, "argv", [str(script), "claim"]):
            hint = config.cli_command()
        if os.name == "nt":
            self.assertEqual(hint, "& '{}' '{}'".format(
                sys.executable.replace("'", "''"), str(script.absolute()).replace("'", "''")
            ))
        else:
            self.assertEqual(shlex.split(hint), [sys.executable, str(script.absolute())])

    def test_installed_and_module_launchers(self):
        for argv0 in ("goldbach-cli", "goldbach-cli.exe"):
            with patch.object(sys, "argv", [argv0]):
                self.assertEqual(config.cli_command(), "goldbach-cli")
                _, warnings, _ = models.lint_model_id("example model")
                self.assertIn("goldbach-cli models --search", warnings[0])
        with patch.object(sys, "argv", ["goldbach_cli/__main__.py"]):
            hint = config.cli_command()
            self.assertIn("-m goldbach_cli", hint.replace("'", ""))
            self.assertNotIn("__main__.py", hint)

    def test_claim_prints_current_commands_and_keeps_launcher_out_of_shell_hook(self):
        gap = {
            "id": "L-goldbach-example", "statement": "True", "module": "Conjectures.Test",
            "file": "lean/Conjectures/Test.lean",
        }
        lease = {"token": "x" * 43, "expires_at": 123}
        output = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(sys, "argv", ["$(example)/goldbach_cli.py", "claim"]),
            patch.object(submissions, "command", side_effect=["", "abc", json.dumps({"gaps": [gap]})]),
            patch.object(submissions, "authenticated_login", return_value="alice"),
            patch.object(submissions, "load_cached_contributor_pass", return_value=None),
            patch.object(submissions, "record_user_lease"),
            patch.object(submissions, "desk", return_value={"gap": gap, "lease": lease}),
            patch.object(submissions.subprocess, "run"),
            redirect_stdout(output),
        ):
            submissions.claim(Path(tmp) / "lease.json", gap["id"], "goldbach")
            hints = json.loads(output.getvalue())["submission"]
            prefix = config.cli_command()
            self.assertEqual(hints["list_providers"], f"{prefix} models --providers")
            self.assertTrue(hints["lookup_models"].startswith(f"{prefix} models --provider "))
            self.assertTrue(hints["command"].startswith(f"{prefix} submit --model "))
            self.assertEqual(hints["status_command"], f"{prefix} status")
            hook = Path(tmp) / "hooks" / "pre-push"
            text = hook.read_text(encoding="utf-8")
            self.assertIn("submit --model", text)
            self.assertNotIn("$(example)", text)
            self.assertNotIn("tools/goldbach.py", text)
            hook.write_text("existing hook", encoding="utf-8")
            lean_guard.install_pre_push_hook(Path(tmp))
            self.assertEqual(hook.read_text(encoding="utf-8"), "existing hook")

    def test_status_hint_selects_the_direct_receipt_instead_of_the_claim(self):
        gap = {"id": "L-erdos-demo", "file": "Example.lean"}
        state = {
            "direct": True, "gap": gap, "kind": "refute", "problem": "erdos",
            "token": "a" * 43, "branch": "task", "handle": "alice", "base": "base",
            "requested": {"pr": 0, "head": "head", "uploaded": True, "submission_id": "old"},
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(sys, "argv", ["goldbach-cli"]),
            patch.object(submissions, "authenticated_login", return_value="alice"),
            patch.object(submissions, "current_branch", return_value="task"),
            patch.object(submissions, "command", side_effect=["", "head", tmp]),
            patch.object(submissions, "read_submission_sources", return_value={"Example.lean": b"proof"}),
            patch.object(entrypoint, "command", return_value=tmp),
            patch.object(catalogue, "command", return_value="head"),
            patch.object(entrypoint, "show_status") as show,
            redirect_stdout(io.StringIO()) as out,
        ):
            # A bare status command would silently pick up a different receipt.
            config.save(Path(tmp) / "goldbach-lease.json", {"gap": gap, "token": "b" * 43})
            key = hashlib.sha256(b"erdos\nL-erdos-demo\nrefute\nhead").hexdigest()
            receipt = Path(tmp) / f"goldbach-direct-{key}.json"
            config.save(receipt, state)
            submissions.submit_private(receipt, state, {})
            command = out.getvalue().split("Check progress with: ")[1].strip()
            self.assertEqual(command, "goldbach-cli status --gap L-erdos-demo --kind refute --problem erdos")
            with patch.object(sys, "argv", command.split()):
                entrypoint.main()
            self.assertEqual(show.call_args.args[0]["token"], state["token"])

    def test_receipt_values_are_quoted_as_one_argument(self):
        value = "O'Brien $(example)"
        with patch.object(sys, "argv", ["goldbach-cli"]):
            hint = config.cli_command("status", "--problem", value)
        if os.name == "nt":
            self.assertEqual(hint, "goldbach-cli status --problem 'O''Brien $(example)'")
        else:
            self.assertEqual(shlex.split(hint), ["goldbach-cli", "status", "--problem", value])

    def test_invalid_lease_shows_installed_recovery_command(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sys, "argv", ["goldbach-cli"]):
            lease = Path(tmp) / "lease.json"
            lease.write_text("{", encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "goldbach-cli release --recover"):
                config.load_lease(lease)
