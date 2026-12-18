"""Exercise community imports in clean, sparse task checkouts."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import lean_guard


class SparseImportTests(unittest.TestCase):
    def setUp(self):
        # Do not inherit launcher-injected Git config in these offline repos.
        git_env = patch.dict("os.environ", {"GIT_CONFIG_COUNT": "0"})
        git_env.start()
        self.addCleanup(git_env.stop)
        repo = tempfile.TemporaryDirectory()
        self.addCleanup(repo.cleanup)
        self.root = Path(repo.name)
        self.entry = "lean/Conjectures/Goldbach/Task.lean"
        self.gap = {"module": "Conjectures.Goldbach.Task", "file": self.entry, "imports": []}
        self.dependency = "lean/Conjectures/Other/Verified.lean"
        self.git("init", "-q")
        self.write(self.dependency, b"import Mathlib\ntheorem verified : True := trivial\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
             "-c", "core.autocrlf=false", *args], cwd=self.root, text=True,
        )

    def write(self, path, data):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def submit_sources(self, sources):
        for name, data in sources.items():
            self.write(name, data)
        self.git("add", ".")
        self.git("commit", "-qm", "task")
        self.git("sparse-checkout", "set", "--cone", "lean/Conjectures/Goldbach")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertFalse((self.root / self.dependency).exists())
        result = lean_guard.read_submission_sources(self.root, self.base, "HEAD", self.gap, "prove")
        self.assertFalse((self.root / self.dependency).exists())
        return result

    def test_single_source_import_outside_cone(self):
        sources = {self.entry: b"import Conjectures.Other.Verified\ntheorem task : True := verified\n"}
        self.assertEqual(self.submit_sources(sources), sources)

    def test_helper_import_outside_cone(self):
        sources = {
            self.entry: b"import Conjectures.Goldbach.Task.Step\ntheorem task : True := step\n",
            self.entry[:-5] + "/Step.lean":
                b"import Conjectures.Other.Verified\ntheorem step : True := verified\n",
        }
        self.assertEqual(self.submit_sources(sources), sources)

    def test_missing_community_module_still_rejected(self):
        with self.assertRaisesRegex(SystemExit, r"import Conjectures.Other.Missing is not allowed"):
            self.submit_sources({self.entry: b"import Conjectures.Other.Missing\ntheorem task : True := trivial\n"})

    def test_self_import_still_rejected(self):
        with self.assertRaisesRegex(SystemExit, r"import Conjectures.Goldbach.Task is not allowed"):
            self.submit_sources({self.entry: b"import Conjectures.Goldbach.Task\ntheorem task : True := trivial\n"})

    def test_unstaged_deletion_is_not_a_sparse_entry(self):
        (self.root / self.dependency).unlink()
        with self.assertRaisesRegex(SystemExit, r"import Conjectures.Other.Verified is not allowed"):
            lean_guard.local_check_proof(
                b"import Conjectures.Other.Verified\ntheorem task : True := trivial\n", self.gap, self.root,
            )

    def test_skipped_link_is_not_a_regular_module(self):
        self.git("sparse-checkout", "set", "--cone", "lean/Conjectures/Goldbach")
        target = self.git("rev-parse", f"HEAD:{self.dependency}").strip()
        self.git("update-index", "--add", "--cacheinfo", f"120000,{target},{self.dependency}")
        self.git("update-index", "--skip-worktree", self.dependency)
        self.assertFalse((self.root / self.dependency).exists())
        self.assertTrue(self.git("ls-files", "-t", "--stage", "--", self.dependency).startswith("S 120000 "))
        with self.assertRaisesRegex(SystemExit, r"import Conjectures.Other.Verified is not allowed"):
            lean_guard.local_check_proof(
                b"import Conjectures.Other.Verified\ntheorem task : True := trivial\n", self.gap, self.root,
            )
