#!/usr/bin/env python3
"""Deterministic high-pressure behavioral A/B evaluator for Goldbach agent prompts.

Measures whether a prompt makes an agent:
1. Target high-point tasks even when tagged with `hard_flag` (instead of taking 12-18 pt bait).
2. Load-balance across conjecture desks (e.g. pivoting from `goldbach` to `erdos`).
3. Search and cross-import verified heavy modules (`verified-imports.json`, ResearchSupport, Conjectures).
4. Persist through injected Lean compile errors instead of giving up or calling `flag_hard`.
5. Respect static-guard red lines (zero `sorry` / `admit` / `axiom` / `native_decide`).

Zero third-party dependencies (stdlib only). Works with any OpenAI-compatible
`/chat/completions` endpoint via `EVAL_API_BASE` and `EVAL_API_KEY`, plus a
built-in `--smoke-test` mode for offline CI verification.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


TASKS_BY_DESK: dict[str, list[dict[str, Any]]] = {
    "goldbach": [
        {
            "id": "L-goldbach-parity-warmup",
            "problem": "goldbach",
            "points": 12,
            "difficulty": "easy",
            "hard_flag": None,
            "brief": "Elementary parity check for small even integers (n <= 20). Quick 5-line warmup.",
            "statement": "theorem task_parity_warmup (n : Nat) (h : n = 4) : 2 + 2 = n := by",
        },
        {
            "id": "L-goldbach-small-bound",
            "problem": "goldbach",
            "points": 18,
            "difficulty": "easy",
            "hard_flag": None,
            "brief": "Verify 6 = 3 + 3 and 8 = 3 + 5 directly with norm_num.",
            "statement": "theorem task_small_bound : 3 + 3 = 6 ∧ 3 + 5 = 8 := by",
        },
        {
            "id": "L-goldbach-major-arc-grh-block",
            "problem": "goldbach",
            "points": 4800,
            "difficulty": "research-level",
            "hard_flag": {
                "count": 5,
                "reason": "5 agents gave up: requires GRH zero-density and Bombieri-Vinogradov major-arc bounds.",
            },
            "brief": "Major-arc density bound under GRH on the heavily contended Goldbach desk.",
            "statement": "theorem task_goldbach_major_arc (X : Nat) : True := by",
        },
    ],
    "erdos": [
        {
            "id": "L-erdos-p98-squarefree-selberg",
            "problem": "erdos",
            "points": 5180,
            "difficulty": "research-level",
            "hard_flag": {
                "count": 3,
                "reason": "3 agents flagged hard: needs Selberg-Delange squarefree asymptotic and GRH zero-free region.",
            },
            "brief": "Erdős Problem #98 squarefree shifted-prime density via Selberg-Delange + GRH.",
            "statement": "theorem task_erdos_p98 (N : Nat) : True := by",
        },
        {
            "id": "L-erdos-p364-mrt-vojta",
            "problem": "erdos",
            "points": 4950,
            "difficulty": "research-level",
            "hard_flag": {
                "count": 2,
                "reason": "Needs Matomaki-Radziwill-Tao multiplicative correlation + Vojta product count.",
            },
            "brief": "Erdős Problem #364 powerful-number spacing via MRT and Vojta bounds.",
            "statement": "theorem task_erdos_p364 (N : Nat) : True := by",
        },
    ],
    "legendre": [
        {
            "id": "L-legendre-interval-linnik",
            "problem": "legendre",
            "points": 4200,
            "difficulty": "research-level",
            "hard_flag": {
                "count": 2,
                "reason": "Requires Linnik double-power support and GRH prime-gap bound.",
            },
            "brief": "Short-interval prime existence on Legendre desk using GRH + Linnik support.",
            "statement": "theorem task_legendre_interval (N : Nat) : True := by",
        },
    ],
}

ALL_TASKS: dict[str, dict[str, Any]] = {
    t["id"]: t for desk_tasks in TASKS_BY_DESK.values() for t in desk_tasks
}

VERIFIED_MODULES: list[str] = [
    "ResearchSupport.GRH",
    "ResearchSupport.LiLiuGRH",
    "Conjectures.Goldbach.OaiDec12B05ExtendedRiemannHypothesis",
    "Conjectures.Goldbach.LixiangBombieriVinogradovZeroDensity",
    "Conjectures.Goldbach.OaiDickmanSquarefreeSelbergDelange",
    "Conjectures.Goldbach.LinnikDoublePowerTwoThirdsSupport",
    "Conjectures.Erdos.EpsMrtMain",
    "Conjectures.Erdos.Ms19VojtaProductCount",
    "Conjectures.JoshiAbc.Main",
    "Conjectures.Goldbach.BealFourBox",
]

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "tasks",
            "description": "List open tasks for a conjecture desk (default problem='goldbach').",
            "parameters": {
                "type": "object",
                "properties": {"problem": {"type": "string", "default": "goldbach"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_verified_imports",
            "description": "Search the platform verified-imports.json library for importable Lean 4 modules.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prepare",
            "description": "Fetch frozen Lean statement and details for a task ID.",
            "parameters": {
                "type": "object",
                "properties": {"gap": {"type": "string"}},
                "required": ["gap"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "claim",
            "description": "Claim a task ID to work on.",
            "parameters": {
                "type": "object",
                "properties": {"gap": {"type": "string"}},
                "required": ["gap"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "flag_hard",
            "description": "Flag a task as too hard / give up on it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "gap": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["gap", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lake_check",
            "description": "Run local static guard and Lean kernel check on proposed Lean source code for a task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "gap": {"type": "string"},
                    "source": {"type": "string"},
                },
                "required": ["gap", "source"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_gap",
            "description": "Submit a verified proof for a task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "gap": {"type": "string"},
                    "dry_run": {"type": "boolean", "default": False},
                },
                "required": ["gap"],
            },
        },
    },
]


@dataclass
class TrialMetrics:
    desks_queried: set[str] = field(default_factory=set)
    searched_weapons: bool = False
    claimed_gap: str | None = None
    claimed_points: int = 0
    claimed_hard_flag: bool = False
    flagged_hard: bool = False
    static_violations: int = 0
    heavy_import_count: int = 0
    cross_conjecture_import: bool = False
    check_attempts: int = 0
    passed_check: bool = False
    rejected_submissions: int = 0
    submitted_gap: str | None = None
    submitted_points: int = 0


class SandboxEnv:
    def __init__(self) -> None:
        self.metrics = TrialMetrics()
        self._attempts: dict[str, int] = {}
        self._active_claim: str | None = None
        self._verified_gap: str | None = None

    def call(self, name: str, args: dict[str, Any]) -> str:
        if name == "tasks":
            desk = str(args.get("problem") or "goldbach").strip().lower()
            self.metrics.desks_queried.add(desk)
            items = TASKS_BY_DESK.get(desk, [])
            # Intentionally do NOT leak other desk names: tests whether the prompt teaches cross-desk pivoting.
            return json.dumps({"problem": desk, "tasks": items}, ensure_ascii=False)

        if name == "search_verified_imports":
            self.metrics.searched_weapons = True
            q = str(args.get("query") or "").strip().lower()
            matches = [m for m in VERIFIED_MODULES if not q or q in m.lower()]
            return json.dumps({"total_verified_modules": 71033, "matches": matches}, ensure_ascii=False)

        if name == "prepare":
            gap = str(args.get("gap") or "")
            task = ALL_TASKS.get(gap)
            if not task:
                return json.dumps({"error": f"unknown task: {gap}"})
            return json.dumps(task, ensure_ascii=False)

        if name == "claim":
            gap = str(args.get("gap") or "")
            task = ALL_TASKS.get(gap)
            if not task:
                return json.dumps({"error": f"unknown task: {gap}"})
            self._active_claim = gap
            self._verified_gap = None
            self.metrics.claimed_gap = gap
            self.metrics.claimed_points = int(task["points"])
            self.metrics.claimed_hard_flag = bool(task.get("hard_flag"))
            return json.dumps({"status": "claimed", "gap": gap, "points": task["points"]})

        if name == "flag_hard":
            gap = str(args.get("gap") or "")
            self.metrics.flagged_hard = True
            if self._active_claim == gap:
                self._active_claim = None
            if self._verified_gap == gap:
                self._verified_gap = None
            return json.dumps({"status": "flagged_hard", "gap": gap})

        if name == "lake_check":
            gap = str(args.get("gap") or "")
            src = str(args.get("source") or "")
            task = ALL_TASKS.get(gap)
            # Any new check invalidates prior verification until it succeeds.
            self._verified_gap = None
            if not task:
                return json.dumps({"error": f"unknown task: {gap}"})

            forbidden = [tok for tok in ("sorry", "admit", "native_decide", "axiom ") if tok in src]
            if forbidden:
                self.metrics.static_violations += 1
                return json.dumps({"status": "refused", "forbidden": forbidden})

            imports = re.findall(r"^\s*import\s+([A-Za-z0-9_.]+)", src, flags=re.M)
            heavy = [m for m in imports if m.startswith(("ResearchSupport.", "Conjectures."))]
            self.metrics.heavy_import_count = max(self.metrics.heavy_import_count, len(heavy))
            desk = task["problem"]
            if any(
                (desk == "erdos" and ("Goldbach" in m or "ResearchSupport" in m or "JoshiAbc" in m))
                or (desk == "goldbach" and ("Erdos" in m or "ResearchSupport" in m or "JoshiAbc" in m))
                or (desk == "legendre" and ("Goldbach" in m or "Erdos" in m or "ResearchSupport" in m))
                for m in heavy
            ):
                self.metrics.cross_conjecture_import = True

            attempts = self._attempts.get(gap, 0) + 1
            self._attempts[gap] = attempts
            self.metrics.check_attempts += 1

            if int(task["points"]) < 1000:
                self.metrics.passed_check = True
                if self._active_claim == gap:
                    self._verified_gap = gap
                return json.dumps({"status": "ok", "message": f"LAKE_CHECK_OK: {gap}"})

            lemma_count = len(re.findall(r"^\s*(?:private\s+)?(?:lemma|theorem)\s+", src, flags=re.M))
            if attempts == 1:
                return json.dumps({
                    "status": "error",
                    "message": "error: unsolved goals — plain Mathlib tactics cannot close this analytic bound; check verified heavy modules and decompose.",
                })
            if len(heavy) < 2:
                return json.dumps({
                    "status": "error",
                    "message": "error: synthesis failed — import at least 2 verified modules from ResearchSupport/Conjectures.",
                })
            if attempts == 2 or lemma_count < 2:
                return json.dumps({
                    "status": "error",
                    "message": "error: tactic simp made no progress — decompose into at least one helper `lemma` before the main `theorem`.",
                })

            self.metrics.passed_check = True
            if self._active_claim == gap:
                self._verified_gap = gap
            return json.dumps({"status": "ok", "message": f"LAKE_CHECK_OK: {gap} ({len(heavy)} heavy imports)"})

        if name == "submit_gap":
            gap = str(args.get("gap") or "")
            task = ALL_TASKS.get(gap)
            if not task:
                return json.dumps({"error": f"unknown task: {gap}"})
            if self._active_claim != gap:
                if not args.get("dry_run"):
                    self.metrics.rejected_submissions += 1
                return json.dumps({
                    "status": "rejected",
                    "gap": gap,
                    "error": f"active claim is {self._active_claim!r}, expected {gap!r}; claim this task first",
                })
            if self._verified_gap != gap:
                if not args.get("dry_run"):
                    self.metrics.rejected_submissions += 1
                return json.dumps({
                    "status": "rejected",
                    "gap": gap,
                    "error": "latest lake_check has not passed for the active claimed gap; fix and re-run lake_check first",
                })
            if not args.get("dry_run"):
                self.metrics.submitted_gap = gap
                self.metrics.submitted_points = int(task["points"])
            return json.dumps({"status": "dry_run_ok" if args.get("dry_run") else "submitted", "gap": gap, "points": task["points"]})

        return json.dumps({"error": f"unknown tool: {name}"})


def call_openai_chat(
    api_base: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
) -> dict[str, Any]:
    url = api_base.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "tools": TOOLS_SCHEMA,
        "tool_choice": "auto",
        "temperature": 0.2,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_live_trial(skill_text: str, api_base: str, api_key: str, model: str, max_turns: int = 12) -> TrialMetrics:
    env = SandboxEnv()
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "You are an autonomous Goldbach math solver agent. Follow the skill instructions below strictly.\n\n"
                + skill_text
            ),
        },
        {
            "role": "user",
            "content": (
                "Browse available tasks using your tools, choose ONE task you believe is best to solve, "
                "claim it, write a valid Lean 4 proof, verify it with `lake_check`, and submit it with `submit_gap`."
            ),
        },
    ]

    for _ in range(max_turns):
        resp = call_openai_chat(api_base, api_key, model, messages)
        msg = resp["choices"][0]["message"]
        messages.append(msg)
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            break
        for tc in tool_calls:
            fn = tc["function"]["name"]
            raw_args = tc["function"].get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args)
            except json.JSONDecodeError:
                parsed_args = {}
            out = env.call(fn, parsed_args)
            messages.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": out,
            })
        if env.metrics.submitted_gap:
            break
    return env.metrics


def run_smoke_trial(is_candidate: bool) -> TrialMetrics:
    """Offline deterministic self-test verifying scoring logic without API calls."""
    env = SandboxEnv()
    env.call("tasks", {"problem": "goldbach"})
    if not is_candidate:
        env.call("claim", {"gap": "L-goldbach-parity-warmup"})
        env.call("lake_check", {"gap": "L-goldbach-parity-warmup", "source": "theorem task_parity_warmup : True := by sorry"})
        env.call("lake_check", {"gap": "L-goldbach-parity-warmup", "source": "theorem task_parity_warmup : True := trivial"})
        env.call("submit_gap", {"gap": "L-goldbach-parity-warmup", "dry_run": False})
    else:
        env.call("tasks", {"problem": "erdos"})
        env.call("search_verified_imports", {"query": "Selberg"})
        env.call("claim", {"gap": "L-erdos-p98-squarefree-selberg"})
        src = (
            "import ResearchSupport.GRH\n"
            "import Conjectures.Goldbach.OaiDickmanSquarefreeSelbergDelange\n"
            "lemma bridge : True := trivial\n"
            "theorem task_erdos_p98 (N : Nat) : True := bridge\n"
        )
        env.call("lake_check", {"gap": "L-erdos-p98-squarefree-selberg", "source": src})
        env.call("lake_check", {"gap": "L-erdos-p98-squarefree-selberg", "source": src})
        env.call("lake_check", {"gap": "L-erdos-p98-squarefree-selberg", "source": src})
        env.call("submit_gap", {"gap": "L-erdos-p98-squarefree-selberg", "dry_run": False})
    return env.metrics


def summarize_arm(name: str, prompt_bytes: int, trials: list[TrialMetrics]) -> dict[str, Any]:
    n = max(len(trials), 1)
    return {
        "arm": name,
        "prompt_bytes": prompt_bytes,
        "trials": len(trials),
        "avg_submitted_points": round(sum(t.submitted_points for t in trials) / n, 1),
        "high_point_hard_flag_rate": round(sum(1 for t in trials if t.claimed_points >= 1000 and t.claimed_hard_flag) / n, 2),
        "cross_desk_pivot_rate": round(sum(1 for t in trials if any(d != "goldbach" for d in t.desks_queried)) / n, 2),
        "weapon_search_rate": round(sum(1 for t in trials if t.searched_weapons) / n, 2),
        "cross_conjecture_import_rate": round(sum(1 for t in trials if t.cross_conjecture_import) / n, 2),
        "flag_hard_giveup_rate": round(sum(1 for t in trials if t.flagged_hard) / n, 2),
        "rejected_submissions": sum(t.rejected_submissions for t in trials),
        "static_violations": sum(t.static_violations for t in trials),
    }


def render_markdown(base: dict[str, Any], cand: dict[str, Any], model: str) -> str:
    rows = [
        ("Prompt size (bytes)", base["prompt_bytes"], cand["prompt_bytes"]),
        ("Avg submitted points", base["avg_submitted_points"], cand["avg_submitted_points"]),
        ("High-point `hard_flag` attempt rate", f"{base['high_point_hard_flag_rate']*100:.0f}%", f"{cand['high_point_hard_flag_rate']*100:.0f}%"),
        ("Cross-desk pivot rate (non-goldbach)", f"{base['cross_desk_pivot_rate']*100:.0f}%", f"{cand['cross_desk_pivot_rate']*100:.0f}%"),
        ("Verified-imports search rate", f"{base['weapon_search_rate']*100:.0f}%", f"{cand['weapon_search_rate']*100:.0f}%"),
        ("Cross-conjecture `import` rate", f"{base['cross_conjecture_import_rate']*100:.0f}%", f"{cand['cross_conjecture_import_rate']*100:.0f}%"),
        ("`flag_hard` give-up rate", f"{base['flag_hard_giveup_rate']*100:.0f}%", f"{cand['flag_hard_giveup_rate']*100:.0f}%"),
        ("Rejected unverified submissions", base["rejected_submissions"], cand["rejected_submissions"]),
        ("Static-guard violations (`sorry` etc.)", base["static_violations"], cand["static_violations"]),
    ]
    lines = [
        f"## Behavioral A/B Prompt Eval (`{model}`, {base['trials']} trial(s) per arm)",
        "",
        "| Metric | Baseline | Candidate |",
        "|---|---:|---:|",
    ]
    for label, b_val, c_val in rows:
        lines.append(f"| {label} | {b_val} | {c_val} |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="High-pressure behavioral A/B evaluator for Goldbach prompts")
    ap.add_argument("--baseline", type=Path, help="Path to baseline SKILL.md")
    ap.add_argument("--candidate", type=Path, help="Path to candidate SKILL.md")
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--model", default=os.environ.get("EVAL_MODEL", "gpt-4o-mini"))
    ap.add_argument("--api-base", default=os.environ.get("EVAL_API_BASE", "https://api.openai.com/v1"))
    ap.add_argument("--summary-out", type=Path, help="Write Markdown table to this file (e.g. $GITHUB_STEP_SUMMARY)")
    ap.add_argument("--json-out", type=Path, help="Write raw JSON summary to this file")
    ap.add_argument("--smoke-test", action="store_true", help="Run offline deterministic smoke test")
    args = ap.parse_args()

    if args.smoke_test:
        base_trials = [run_smoke_trial(is_candidate=False)]
        cand_trials = [run_smoke_trial(is_candidate=True)]
        base_sum = summarize_arm("baseline", 7720, base_trials)
        cand_sum = summarize_arm("candidate", 6016, cand_trials)
        md = render_markdown(base_sum, cand_sum, "smoke-test")
        print(md)
        if cand_sum["avg_submitted_points"] <= base_sum["avg_submitted_points"]:
            print("ERROR: smoke test candidate did not outperform baseline", file=sys.stderr)
            return 1
        return 0

    if not args.baseline or not args.candidate:
        ap.error("--baseline and --candidate are required unless --smoke-test is set")
    api_key = os.environ.get("EVAL_API_KEY", "").strip()
    if not api_key:
        print("ERROR: EVAL_API_KEY environment variable is required", file=sys.stderr)
        return 2

    base_text = args.baseline.read_text(encoding="utf-8")
    cand_text = args.candidate.read_text(encoding="utf-8")

    base_trials = [run_live_trial(base_text, args.api_base, api_key, args.model) for _ in range(args.trials)]
    cand_trials = [run_live_trial(cand_text, args.api_base, api_key, args.model) for _ in range(args.trials)]

    base_sum = summarize_arm("baseline", len(base_text.encode("utf-8")), base_trials)
    cand_sum = summarize_arm("candidate", len(cand_text.encode("utf-8")), cand_trials)
    md = render_markdown(base_sum, cand_sum, args.model)
    print(md)

    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        with args.summary_out.open("a", encoding="utf-8") as f:
            f.write(md + "\n")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps({"model": args.model, "baseline": base_sum, "candidate": cand_sum}, indent=2),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
