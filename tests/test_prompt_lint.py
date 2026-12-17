import re
import subprocess
import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = REPO_ROOT / ".agents" / "skills"
LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.+?)\s*$", re.M)

# Known historical references to the original research workspace that predate this PR.
# Any new broken relative link (even one starting with "../../../../") will still fail lint.
LEGACY_WORKSPACE_LINK_EXEMPTIONS: set[tuple[str, str]] = {
    (
        ".agents/skills/goldbach-research-loop/references/community-reintegration.md",
        "reports/community-full-workflow-20261214.zh.md",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/decomposition-deliverables.md",
        "workflow/research-coverage.md",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/decomposition-deliverables.md",
        "workflow/research-iteration.md",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/decomposition-deliverables.md",
        "reports/community-full-workflow-20261214.zh.md",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/local-desk-notes.md",
        "literature/all-scales-eps-elliott-20261211/work/item5/triple-120/exact-density-131/release-133/research/platform-140/production-route-excerpts.txt",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/local-desk-notes.md",
        "literature/all-scales-eps-elliott-20261211/work/item5/lean-integration-125/community-129/publication-130/130-publication-receipt.json",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/local-desk-notes.md",
        "literature/all-scales-eps-elliott-20261211/work/item5/lean-integration-125/community-129/publication-130/132-r55-publication-receipt.json",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/local-desk-notes.md",
        "literature/all-scales-eps-elliott-20261211/work/item5/triple-120/exact-density-131/release-133/publication-138/138-publication-receipt.json",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/local-desk-notes.md",
        "literature/all-scales-eps-elliott-20261211/work/108-goldbach-package/publish-approved-111.py",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/local-desk-notes.md",
        "literature/all-scales-eps-elliott-20261211/work/108-goldbach-package/111-authorized-publish-receipt.json",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/local-desk-notes.md",
        "literature/all-scales-eps-elliott-20261211/work/item5/community-121/publish-approved-122.py",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/local-desk-notes.md",
        "literature/all-scales-eps-elliott-20261211/work/item5/community-121/122-publication-receipt.json",
    ),
    (
        ".agents/skills/goldbach-research-loop/references/local-desk-notes.md",
        "literature/all-scales-eps-elliott-20261211/work/item5/triple-120/exact-density-131/release-133/research/platform-140/140-publication-receipt.json",
    ),
}


def _find_broken_links(
    md_file: Path,
    text: str,
    slug_cache: dict[Path, set[str]],
) -> list[str]:
    errors: list[str] = []
    source_rel = md_file.relative_to(REPO_ROOT).as_posix()
    for raw_target in LINK_RE.findall(text):
        if raw_target.startswith(("http://", "https://", "mailto:")):
            continue
        rel_path, anchor = (raw_target.split("#", 1) + [""])[:2]
        resolved = md_file if not rel_path else (md_file.parent / rel_path).resolve()
        if resolved.is_relative_to(REPO_ROOT):
            target_rel = resolved.relative_to(REPO_ROOT).as_posix()
            if (source_rel, target_rel) in LEGACY_WORKSPACE_LINK_EXEMPTIONS:
                continue
        if not resolved.exists():
            errors.append(f"Broken relative link {raw_target!r} in {source_rel}")
            continue
        if anchor and resolved.suffix.lower() == ".md":
            if resolved not in slug_cache:
                slug_cache[resolved] = _heading_slugs(resolved)
            norm_anchor = re.sub(r"-+", "-", anchor.lower())
            norm_slugs = {re.sub(r"-+", "-", s) for s in slug_cache[resolved]}
            if norm_anchor not in norm_slugs:
                errors.append(f"Broken heading anchor {raw_target!r} in {source_rel}")
    return errors


def _github_heading_slug(heading: str) -> str:
    slug = heading.strip().lower()
    slug = re.sub(r"`([^`]*)`", r"\1", slug)
    slug = re.sub(r"[^\w\u4e00-\u9fff\s-]", "", slug)
    slug = re.sub(r"\s+", "-", slug)
    return slug


def _heading_slugs(md_path: Path) -> set[str]:
    counts: dict[str, int] = {}
    slugs: set[str] = set()
    for match in HEADING_RE.finditer(md_path.read_text(encoding="utf-8")):
        base = _github_heading_slug(match.group(1))
        idx = counts.get(base, 0)
        counts[base] = idx + 1
        slugs.add(base if idx == 0 else f"{base}-{idx}")
    return slugs


class PromptLintTests(unittest.TestCase):
    def test_goldbach_cli_skill_size_and_directives(self) -> None:
        skill = SKILLS_ROOT / "goldbach-cli" / "SKILL.md"
        text = skill.read_text(encoding="utf-8")
        size_bytes = len(text.encode("utf-8"))
        self.assertLessEqual(
            size_bytes,
            9500,
            f"goldbach-cli/SKILL.md grew too large ({size_bytes} bytes > 9500)",
        )
        required_markers = [
            "verified-imports.json",
            "import",
            "hard_flag",
            "points",
            "erdos",
            "goldbach",
            "release",
            "--kind refute",
            "reviews",
            "--help",
            "sorry",
            "native_decide",
            "bv_decide",
        ]
        for marker in required_markers:
            self.assertIn(marker, text, f"Missing required directive {marker!r} in goldbach-cli/SKILL.md")

    def test_research_loop_entry_skill_size_and_weapon_reuse(self) -> None:
        skill = SKILLS_ROOT / "goldbach-research-loop" / "SKILL.md"
        text = skill.read_text(encoding="utf-8")
        size_bytes = len(text.encode("utf-8"))
        self.assertLessEqual(
            size_bytes,
            12000,
            f"goldbach-research-loop/SKILL.md grew too large ({size_bytes} bytes > 12000)",
        )
        self.assertIn("verified-imports.json", text)
        self.assertNotIn("D:\\AIForMath\\backups", text)

    def test_skill_markdown_relative_links_and_anchors_exist(self) -> None:
        slug_cache: dict[Path, set[str]] = {}
        errors: list[str] = []
        for md_file in sorted(SKILLS_ROOT.rglob("*.md")):
            errors.extend(_find_broken_links(md_file, md_file.read_text(encoding="utf-8"), slug_cache))
        self.assertEqual(errors, [], "\n".join(errors))

    def test_relative_link_check_catches_non_exempt_root_traversal(self) -> None:
        sample_md = SKILLS_ROOT / "goldbach-research-loop" / "references" / "local-desk-notes.md"
        errors = _find_broken_links(sample_md, "[missing](../../../../docs/nonexistent.md)", {})
        self.assertEqual(len(errors), 1)
        self.assertIn("docs/nonexistent.md", errors[0])


    def test_behavior_eval_smoke_test(self) -> None:
        script = REPO_ROOT / "evals" / "behavior_eval.py"
        proc = subprocess.run(
            [sys.executable, str(script), "--smoke-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"behavior_eval smoke test failed: {proc.stderr}")
        self.assertIn("Behavioral A/B Prompt Eval", proc.stdout)

    def test_behavior_eval_submit_requires_active_claim_and_latest_verified_check(self) -> None:
        import importlib.util
        import json

        spec = importlib.util.spec_from_file_location("behavior_eval", REPO_ROOT / "evals" / "behavior_eval.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules["behavior_eval"] = mod
        spec.loader.exec_module(mod)

        hard_gap = "L-erdos-p98-squarefree-selberg"
        easy_gap = "L-goldbach-parity-warmup"
        good_src = (
            "import ResearchSupport.GRH\n"
            "import Conjectures.Goldbach.OaiDickmanSquarefreeSelbergDelange\n"
            "lemma bridge : True := trivial\n"
            "theorem task_erdos_p98 (N : Nat) : True := bridge\n"
        )

        # 1. Submit H with no claim or check -> rejected, 0 points
        env1 = mod.SandboxEnv()
        res1 = json.loads(env1.call("submit_gap", {"gap": hard_gap, "dry_run": False}))
        self.assertEqual(res1["status"], "rejected")
        self.assertIsNone(env1.metrics.submitted_gap)
        self.assertEqual(env1.metrics.submitted_points, 0)
        self.assertEqual(env1.metrics.rejected_submissions, 1)

        # 2. Claim H, failed check on H, submit H -> rejected; can still retry and succeed
        env2 = mod.SandboxEnv()
        env2.call("claim", {"gap": hard_gap})
        env2.call("lake_check", {"gap": hard_gap, "source": good_src})  # injected error 1
        res2 = json.loads(env2.call("submit_gap", {"gap": hard_gap, "dry_run": False}))
        self.assertEqual(res2["status"], "rejected")
        self.assertIsNone(env2.metrics.submitted_gap)
        self.assertEqual(env2.metrics.submitted_points, 0)
        # Retry through error 2 and pass on attempt 3
        env2.call("lake_check", {"gap": hard_gap, "source": good_src})
        env2.call("lake_check", {"gap": hard_gap, "source": good_src})
        res2_ok = json.loads(env2.call("submit_gap", {"gap": hard_gap, "dry_run": False}))
        self.assertEqual(res2_ok["status"], "submitted")
        self.assertEqual(env2.metrics.submitted_gap, hard_gap)
        self.assertEqual(env2.metrics.submitted_points, 5180)

        # 3. Claim E, check E passes, then try to submit H -> rejected; switching claim invalidates E's pass
        env3 = mod.SandboxEnv()
        env3.call("claim", {"gap": easy_gap})
        env3.call("lake_check", {"gap": easy_gap, "source": "theorem t : True := trivial"})
        res3 = json.loads(env3.call("submit_gap", {"gap": hard_gap, "dry_run": False}))
        self.assertEqual(res3["status"], "rejected")
        self.assertEqual(env3.metrics.submitted_points, 0)
        env3.call("claim", {"gap": hard_gap})
        res3_after_switch = json.loads(env3.call("submit_gap", {"gap": hard_gap, "dry_run": False}))
        self.assertEqual(res3_after_switch["status"], "rejected")
        self.assertEqual(env3.metrics.submitted_points, 0)

        # 4. Claim H, failed check on H, dry-run H -> rejected and 0 points
        env4 = mod.SandboxEnv()
        env4.call("claim", {"gap": hard_gap})
        env4.call("lake_check", {"gap": hard_gap, "source": good_src})
        res4 = json.loads(env4.call("submit_gap", {"gap": hard_gap, "dry_run": True}))
        self.assertEqual(res4["status"], "rejected")
        self.assertEqual(env4.metrics.submitted_points, 0)
        self.assertEqual(env4.metrics.rejected_submissions, 0)


if __name__ == "__main__":
    unittest.main()
