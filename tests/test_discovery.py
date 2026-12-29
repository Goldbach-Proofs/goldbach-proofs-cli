"""Discovery must also work in a new, signed-out proof workspace."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import discovery, entrypoint, mcp_server, models


def invoke(*args):
    out = io.StringIO()
    with patch.object(sys, "argv", ["goldbach-cli", *args]), redirect_stdout(out):
        entrypoint.main()
    return out.getvalue()


class DiscoveryTests(unittest.TestCase):
    def test_doctor_is_offline_read_only_and_omits_values(self):
        with tempfile.TemporaryDirectory() as tmp, (
            patch.dict(os.environ, {
                "GB_URL": "https://user:secret@other.invalid:1010/path?key=secret",
                "GB_TOKEN": "secret", "GOLDBACH_AUTH_PASS": "secret",
                "XDG_CONFIG_HOME": tmp, "XDG_STATE_HOME": tmp,
            }, clear=True)
        ), patch.object(discovery, "SITE", "https://desk.invalid"), (
            patch("urllib.request.OpenerDirector.open", side_effect=AssertionError)
        ), patch("subprocess.run", side_effect=AssertionError):
            text = invoke("doctor", "--json")
            self.assertEqual(list(Path(tmp).iterdir()), [])
        info = json.loads(text)
        self.assertNotIn("secret", text)
        self.assertEqual(info["v3_site"], "https://other.invalid:1010")
        self.assertEqual(info["desk_site"], "https://desk.invalid")
        self.assertEqual(info["launcher"], "goldbach-cli")
        self.assertIn("sites differ", " ".join(info["next_steps"]))
        self.assertTrue(all(info["bundled_skills"].values()))

    def test_offline_inventory_prints_installed_sources_and_real_tool_schemas(self):
        with patch.object(mcp_server, "build_mcp_client", side_effect=AssertionError):
            self.assertEqual(json.loads(invoke("mcp", "--list-tools"))["tools"], mcp_server.TOOLS)
        skills = json.loads(invoke("skills", "list", "--json"))
        self.assertEqual({row["name"] for row in skills}, set(discovery.SKILLS))
        for row in skills:
            self.assertTrue(row["available"])
            self.assertTrue(Path(row["path"]).is_absolute())
            self.assertIn("name: " + row["name"], invoke("skills", "show", row["name"]))

    def test_single_tool_schema_uses_exact_names_without_invoking_anything(self):
        with patch.object(mcp_server, "build_mcp_client", side_effect=AssertionError):
            for tool in mcp_server.TOOLS:
                self.assertEqual(json.loads(invoke("mcp", "--tool", tool["name"])), tool)
            for args in (("--tool", "exchange"), ("--list-tools", "--tool", "goldbach_get_task")):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                    invoke("mcp", *args)
                self.assertEqual(exc.exception.code, 2)

    def test_export_preserves_references_and_refuses_to_replace_user_files(self):
        with tempfile.TemporaryDirectory(prefix="技能 test ") as tmp:
            parent = Path(tmp) / ".agents" / "skills"
            name = "goldbach-research-loop"
            args = ("skills", "install", name, "--dest", str(parent))
            invoke(*args)
            for key in ("SKILL.md", "scripts/preflight.py", "references/first-run-setup.md",
                        "examples/sample-batch.json"):
                self.assertEqual((parent / name / key).read_bytes(),
                                 (discovery.skills_root() / name / key).read_bytes())
            target = parent / name / "SKILL.md"
            target.write_text("local edits", encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "already exists"):
                invoke(*args)
            self.assertEqual(target.read_text(encoding="utf-8"), "local edits")

    def test_source_export_ignores_local_state_and_rejects_nested_destination(self):
        # Use different spellings of the same root, as on Windows with 8.3 temp paths.
        with tempfile.TemporaryDirectory(dir=".") as tmp, patch.object(
            discovery, "skills_root", return_value=Path(Path(tmp).name)
        ):
            skill = Path(tmp).resolve() / "goldbach-cli"
            skill.mkdir()
            for name in ("SKILL.md", ".env", "auth.json", "local.txt"):
                (skill / name).touch()
            args = ("skills", "install", skill.name, "--dest")
            with self.assertRaisesRegex(SystemExit, "outside"):
                invoke(*args, str(skill / "nested"))
            dest = Path(tmp) / "dest"
            invoke(*args, str(dest))
            self.assertEqual([p.name for p in (dest / skill.name).iterdir()], ["SKILL.md"])

    def test_models_offline_and_network_fallback_share_the_packaged_index(self):
        with patch("urllib.request.OpenerDirector.open", side_effect=EOFError) as network:
            offline = json.loads(invoke("models", "--offline", "--json"))
            network.assert_not_called()
            with redirect_stderr(io.StringIO()):
                fallback, source = models.fetch_models()
        self.assertEqual(source, "local")
        self.assertGreater(offline["models_total"], 0)
        self.assertEqual(offline["models_total"], fallback["models_total"])
        filtered = models.local_model_catalog(provider=offline["models"][0]["provider"], limit=1)
        self.assertEqual(len(filtered["models"]), 1)

    def test_public_import_search_returns_paths_without_auth(self):
        with patch.object(discovery, "Client") as client:
            client.return_value.fetch_verified_imports.return_value = {
                "Lib.First.Abc": "a", "New.Other": "b", "Lib.Second.Abc": "c",
            }
            data = json.loads(invoke("imports", "ABC", "--limit", "1", "--json"))
            client.assert_called_once_with(discovery.SITE)
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["modules"], [
            {"module": "Lib.First.Abc", "sha256": "a", "file": "lean/Lib/First/Abc.lean"},
        ])
        with patch.object(discovery, "Client", side_effect=AssertionError):
            for args in (("x", "--limit", "0"), ("x", "--limit", "201"), (" ",)):
                with self.assertRaises(SystemExit):
                    invoke("imports", *args)
            with self.assertRaisesRegex(SystemExit, "--offset"):
                invoke("imports", "x", "--offset", "-1")

    def test_imports_offset_pages_the_filtered_sorted_matches(self):
        modules = {f"Lib.Binary{i:03}": str(i) for i in reversed(range(201))}
        modules["Lib.Abc"] = "unrelated"
        with patch.object(discovery, "Client") as client:
            client.return_value.fetch_verified_imports.return_value = modules
            first = json.loads(invoke("imports", "binary", "--limit", "200", "--json"))
            last = json.loads(invoke("imports", "binary", "--offset", "200", "--json"))
            past = json.loads(invoke("imports", "binary", "--offset", "201", "--json"))
            text = invoke("imports", "binary", "--offset", "199", "--limit", "1")
        self.assertEqual(first["total"], 201)
        self.assertEqual(last["total"], 201)
        self.assertEqual([m["module"] for m in first["modules"] + last["modules"]],
                         sorted(m for m in modules if "Binary" in m))
        self.assertEqual(past, {"total": 201, "modules": []})
        self.assertEqual(text.splitlines()[1:], ["Lib.Binary199  lean/Lib/Binary199.lean"])
