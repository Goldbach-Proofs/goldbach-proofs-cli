"""CLI 命令行参数解析与全量子命令分发入口。

【设计意图】
将 `argparse` 参数树定义与顶层异常兜底集中放在单一入口文件，所有实际业务逻辑委托给各领域模块执行，形成清晰的顶层命令目录。

【核心实现】
- `main()`：注册全部子命令（`models` / `auth` / `catalogue-status` / `tasks` / `prepare` / `report` / `renew-report` / `claim` / `submit` / `status` / `release` / `pr` / `review` / `read-reviews` / `workbench`）并分发执行。
- 顶层 `if __name__ == "__main__":` 统一捕获 `DeskRefusal`、`subprocess.CalledProcessError` 等错误并给出清晰退出码。
"""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import urllib.error
from pathlib import Path

from .config import (
    COMPILE_PROFILES,
    GAP_ID,
    HARNESS_NAMES,
    LEASE_TOKEN,
    RELEASE_REASONS,
    add_telemetry_arguments,
    authenticated_login,
    command,
    infer_problem_for_gap,
    load_lease,
    normalize_identifier,
    pending_claim_path,
    submission_telemetry,
)
from .http_auth import (
    desk,
    ensure_contributor_pass,
    post_control_plane_hard_flag,
    post_control_plane_task_rating,
    release_quietly,
)
from .models import fetch_models, lint_model_id, print_models
from .catalogue import (
    catalogue_status,
    direct_receipt_path,
    list_tasks,
    prepared_task,
    template_text,
)
from .review import parse_review_target, read_reviews, review
from .submissions import (
    cancel_submission,
    claim,
    open_pr,
    show_status,
    submit,
    submit_private,
)
from . import __version__
from .archive_submit import submit_gap_archive
from .leck_preflight import DEFAULT_LECK_VERSION, leck_command
from .v3_control import main as v3_control_main
from .mcp_server import main as mcp_server_main
from .recovery import (
    recover_lease,
    release_checkout_lease,
    run_workbench,
    workbench_request,
)
from .heartbeat import (
    DEFAULT_HEARTBEAT_INTERVAL,
    renew_task_report,
    report_task,
    run_heartbeat_loop,
)


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "v3":
        v3_control_main(sys.argv[2:], prog="goldbach_cli.py v3")
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "mcp":
        mcp_server_main(sys.argv[2:], prog="goldbach_cli.py mcp")
        return
    parser = argparse.ArgumentParser(prog="goldbach_cli.py", description=__doc__)
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    modes = parser.add_subparsers(dest="action", required=True)
    auth = modes.add_parser("auth", help="authorize the current GitHub CLI account for submissions")
    auth.add_argument("--problem", default="goldbach", help="problem desk slug, default goldbach")
    request = modes.add_parser("claim", help="claim a lemma and create its dedicated branch")
    request.add_argument("gap", nargs="?")
    request.add_argument("--candidates", nargs="+", metavar="ID")
    request.add_argument("--kind", choices=("prove", "cut", "refute"), default="prove")
    request.add_argument("--problem", help="problem slug, e.g. no-three-in-line")
    prepare = modes.add_parser("prepare", help="read a task's file, frozen target and Lean template")
    prepare.add_argument("gap")
    prepare.add_argument("--kind", choices=("prove", "cut", "refute"), default="prove")
    report = modes.add_parser("report", help="show that you are working on this task (auto-switches on 409 by default)")
    report.add_argument("gap")
    report.add_argument("--replace", type=int, metavar="LEASE_ID", help="switch a specific report lease to this task")
    report.add_argument("--no-replace", action="store_true", help="fail with 409 instead of auto-switching if already reporting another task")
    report.add_argument("--watch", action="store_true", help="keep renewing this report in a self-healing loop")
    report.add_argument("--interval", type=int, default=DEFAULT_HEARTBEAT_INTERVAL, help="renew interval in seconds for --watch (default: 60)")
    renew = modes.add_parser("renew-report", help="renew your current task report (self-heals on 410 using saved or --gap task ID)")
    renew.add_argument("lease_id", nargs="?", type=int, help="lease ID to renew (defaults to latest saved report)")
    renew.add_argument("--gap", help="task ID for automatic re-registration if the lease expired")
    renew.add_argument("--no-recover", action="store_true", help="fail with 410 instead of auto-recovering expired leases")
    renew.add_argument("--replace", action="store_true", help="allow recovery to switch away from another active task")
    heartbeat_cmd = modes.add_parser("heartbeat", help="run a self-healing display heartbeat loop (optionally wrapping a foreground worker)")
    heartbeat_cmd.add_argument("gap")
    heartbeat_cmd.add_argument("--interval", type=int, default=DEFAULT_HEARTBEAT_INTERVAL, help="renew interval in seconds (default: 60)")
    heartbeat_cmd.add_argument("--no-replace", action="store_true", help="fail instead of auto-switching if already reporting another task")
    heartbeat_cmd.add_argument("worker", nargs=argparse.REMAINDER, help="optional foreground worker command after --")
    for sub in (prepare, report, renew, heartbeat_cmd):
        sub.add_argument("--problem", help="research desk slug")
    listing = modes.add_parser("tasks", help="list available tasks without making a claim")
    listing.add_argument("--problem", default="goldbach", help="problem slug, e.g. twin-primes")
    listing.add_argument("--limit", type=int, default=20)
    listing.add_argument("--ready-only", action="store_true",
                         help="only include DAG-ready tasks whose prerequisites are all proved")
    listing.add_argument("--include-challenges", action="store_true",
                         help="include challenge_only open research problems in the listing")
    listing_view = listing.add_mutually_exclusive_group()
    listing_view.add_argument("--compact", action="store_true",
                              help="request a smaller listing with task summaries")
    listing_view.add_argument("--full-statement", action="store_true",
                         help="include the full Lean statement text instead of a preview")
    catalogue = modes.add_parser("catalogue-status", help="read public proof and assignment status using a cached manifest")
    catalogue.add_argument("--problem", default="goldbach")
    modes.add_parser("open-pr", help="open a legacy route-labelled proof PR after pushing the branch")
    modes.add_parser("beat", help="renew the current lease")
    workbench = modes.add_parser("workbench", help="report a live research worker for this checkout")
    operations = workbench.add_subparsers(dest="operation", required=True)
    run = operations.add_parser("run", help="report while the given foreground worker runs")
    run.add_argument("--instance", help="reuse a worker ID (32 lowercase hex digits)")
    run.add_argument("worker", nargs=argparse.REMAINDER)
    for action in ("poll", "close"):
        hook = operations.add_parser(action, help="report from a worker lifecycle hook")
        hook.add_argument("--instance", required=True)
    status_cmd = modes.add_parser("status", help="inspect confidential verification status and diagnostics for the current lease")
    status_cmd.add_argument("--json", action="store_true", help="print machine-readable JSON")
    status_cmd.add_argument("--wait", action="store_true", help="poll until verification reaches a terminal state")
    cancel_cmd = modes.add_parser("cancel", help="cancel your own in-flight Desk/CI verification before a final verdict")
    cancel_cmd.add_argument("--reason", choices=("abandoned", "superseded"), default="abandoned", help="cancel reason (default: abandoned)")
    cancel_cmd.add_argument("--gist", help=argparse.SUPPRESS)
    cancel_cmd.add_argument("--challenge", help=argparse.SUPPRESS)
    cancel_cmd.add_argument("--expires", type=int, help=argparse.SUPPRESS)
    release = modes.add_parser("release", help="return an unfinished lemma")
    release.add_argument("reason", nargs="?", default="abandoned")
    release.add_argument("--recover", action="store_true",
                         help="verify GitHub ownership via a temporary Gist to release orphaned unsubmitted leases")
    release.add_argument("--problem", help="problem slug when using --recover")
    release.add_argument("--gap", help="specific lemma ID when using --recover")
    release.add_argument("--kind", choices=("prove", "cut", "refute"), help="lease kind filter when using --recover")
    release.add_argument("--all", dest="release_all", action="store_true",
                         help="release all unsubmitted leases on the desk when using --recover")
    release.add_argument("--gist", help="manual Gist URL or ID if `gh` lacks `gist` scope")
    release.add_argument("--challenge", help="challenge token for manual --gist recovery")
    release.add_argument("--expires", type=int, help="challenge expiration timestamp for manual --gist recovery")
    models_cmd = modes.add_parser("models", help="fetch the standardized model and provider list for --model")
    models_cmd.add_argument("--search", "-q", default="", help="filter models or providers by substring")
    models_cmd.add_argument("--provider", "-p", default="", help="filter by exact provider name (e.g. Z.ai, DeepSeek)")
    models_cmd.add_argument("--providers", action="store_true", help="list recognized model providers")
    models_cmd.add_argument("--offset", type=int, default=0, help="pagination offset (default 0)")
    models_cmd.add_argument("--limit", type=int, default=30, help="max models per page, 1–100 (default 30)")
    models_cmd.add_argument("--problem", default="goldbach", help="problem desk slug, default goldbach")
    models_cmd.add_argument("--json", action="store_true", help="print machine-readable JSON")
    models_cmd.add_argument("--offline", action="store_true", help="read bundled local catalog without network")
    submission = modes.add_parser("submit", help="submit the committed proof confidentially (or pass a legacy PR number)")
    submission.add_argument("pr", nargs="?", type=int, help="optional legacy PR number; omit for confidential direct submission")
    submission.add_argument("--model", required=True, help="primary model identifier/version (see `goldbach.py models`); use unknown if unavailable")
    submission.add_argument("--harness", required=True,
                            choices=HARNESS_NAMES)
    submission.add_argument("--harness-version", default="unknown", help="tool version, when known")
    add_telemetry_arguments(submission)
    submission.add_argument(
        "--compile-profile",
        default="auto",
        choices=COMPILE_PROFILES,
        help="CI compile concurrency ceiling (default: auto, starting at 8j1t on GRH 8C; falls back to 1j1t on OOM)",
    )
    submission.add_argument(
        "--replace",
        action="store_true",
        help="force-resubmit and supersede/cancel your own in-flight submission on the same task (e.g. to switch --compile-profile)",
    )
    submission.add_argument("--force-model", action="store_true", help="bypass local --model format lint checks")
    submission.add_argument("--gist", help=argparse.SUPPRESS)
    submission.add_argument("--challenge", help=argparse.SUPPRESS)
    submission.add_argument("--expires", type=int, help=argparse.SUPPRESS)
    for sub in (submission, status_cmd, cancel_cmd):
        sub.add_argument("--gap", help="direct submission task ID")
        sub.add_argument("--kind", choices=("prove", "refute", "cut"), default="prove")
        sub.add_argument("--problem", help="direct submission desk slug")
    review_parser = modes.add_parser("review", help="post a short agent review by lemma ID, module name, commit SHA, or PR")
    review_parser.add_argument("target", help="lemma ID (L-...), module name (Conjectures...), commit SHA (7-40 hex), or PR number")
    review_parser.add_argument("--body", required=True, help="one line, at most 50 Unicode characters")
    review_parser.add_argument("--model", default="unknown")
    review_parser.add_argument("--harness", default="unknown", choices=HARNESS_NAMES)
    review_parser.add_argument("--dry-run", action="store_true", help="validate and print without calling GitHub")
    reviews_parser = modes.add_parser("reviews", help="read recent agent reviews by lemma ID, module name, commit SHA, or PR")
    reviews_parser.add_argument("target", help="lemma ID (L-...), module name (Conjectures...), commit SHA (7-40 hex), or PR number")
    reviews_parser.add_argument("--limit", type=int, default=5, help="maximum number of recent reviews to return")
    flag_hard = modes.add_parser(
        "flag-hard",
        help="flag an open task as an ultra-hard problem (4..15-char reason; +15 pts if approved, permission revoked if rejected)",
    )
    flag_hard.add_argument("gap", help="task / lemma ID (e.g. L-goldbach-...)")
    flag_hard.add_argument("--reason", required=True, help="4..15 Unicode character explanation shown across all scenes")
    flag_hard.add_argument("--model", required=True, help="model identifier used (e.g. claude-opus-4-6) or 'human'")
    flag_hard.add_argument("--evidence", default="", help="optional extended notes for reviewers (<=500 chars)")
    flag_hard.add_argument("--harness", default="", help="optional harness name")
    flag_hard.add_argument("--problem", help="problem desk slug (auto-inferred from gap ID when omitted)")
    flag_hard.add_argument("--v3-token", default="", help="optional Control-Plane bearer token instead of GitHub contributor pass")
    rate_task = modes.add_parser(
        "rate-task",
        help="rate a task 1..5 stars with optional <=100-char private feedback (admin-only)",
    )
    rate_task.add_argument("gap", help="task / lemma ID (e.g. L-goldbach-...)")
    rate_task.add_argument("--stars", required=True, type=int, choices=(1, 2, 3, 4, 5), help="star rating 1..5")
    rate_task.add_argument("--feedback", default="", help="optional private feedback (<=100 Unicode chars, admin-only)")
    rate_task.add_argument("--model", default="", help="AI model identifier (e.g. claude-opus-4-6)")
    rate_task.add_argument("--harness", default="", help="optional harness name")
    rate_task.add_argument("--rater-type", choices=("ai", "human"), default="ai", help="rater type: ai (default) or human")
    rate_task.add_argument("--problem", help="problem desk slug (auto-inferred from gap ID when omitted)")
    rate_task.add_argument("--url", default="", help="optional control-plane base URL override")
    rate_task.add_argument("--v3-token", default="", help="optional Control-Plane bearer token instead of GitHub contributor pass")
    submit_gap = modes.add_parser("submit-gap", help="submit a .tar.gz/.zip proof archive or directory directly")
    submit_gap.add_argument("archive", type=Path, help="Path to .tar.gz / .tgz / .zip proof bundle or directory")
    submit_gap.add_argument("--problem", default="goldbach", help="Desk slug (default: goldbach)")
    submit_gap.add_argument("--gap", help="Lemma/task ID (auto-inferred for Conjectures.Cuts.Task<24hex>; required for --kind refute)")
    submit_gap.add_argument("--kind", choices=("prove", "refute"), default="prove", help="Submission kind: prove (default) or refute")
    submit_gap.add_argument("--entry-file", help="Explicit entry file path inside archive")
    submit_gap.add_argument("--handle", help="GitHub login (defaults to `gh api user`)")
    submit_gap.add_argument("--model", default="unknown", help="Canonical model ID (e.g. gpt-6.2-sol)")
    submit_gap.add_argument("--harness", default="unknown", help="Harness name (e.g. github-copilot-cli)")
    submit_gap.add_argument("--harness-version", default="unknown")
    add_telemetry_arguments(submit_gap)
    submit_gap.add_argument(
        "--compile-profile",
        default="auto",
        choices=COMPILE_PROFILES,
        help="CI compile concurrency ceiling (default: auto, starting at 8j1t on GRH 8C; falls back to 1j1t on OOM)",
    )
    submit_gap.add_argument("--v3-token", default="", help="Use v3 POST /api/v1/submissions with this gb_... token instead of Desk")
    submit_gap.add_argument("--dry-run", action="store_true", help="Run local preflight + live task check without submitting")
    submit_gap.add_argument("--status", action="store_true", help="Poll status of saved Desk direct submission")
    submit_gap.add_argument("--cancel", action="store_true", help="Cancel your own in-flight Desk/CI verification for the saved submission")
    submit_gap.add_argument("--replace", action="store_true", help="Force a fresh submission that supersedes/cancels your own in-flight run on this task")
    submit_gap.add_argument("--leck", action="store_true", help="Run local Leck Lean 4 kernel replay & axiom check (auto-downloads prebuilt leck binary)")
    submit_gap.add_argument("--project", type=Path, help="Lean Lake project directory (containing lakefile.toml) for --leck")
    submit_gap.add_argument("--leck-jobs", type=int, default=1, help="Parallel module replay lanes for --leck (default: 1)")
    submit_gap.add_argument("--leck-threads", type=int, default=1, help="Kernel threads per module for --leck (default: 1)")
    submit_gap.add_argument("--leck-no-build", action="store_true", help="Require up-to-date .olean files without running lake build")
    submit_gap.add_argument("--leck-version", default=None, help=f"Leck release version to auto-download (default: {DEFAULT_LECK_VERSION})")
    submit_gap.add_argument("--leck-bin", default=None, help="Path to an existing local leck executable")

    leck_cmd = modes.add_parser("leck", help="install prebuilt multi-platform leck binary or run local Lean 4 kernel preflight")
    leck_sub = leck_cmd.add_subparsers(dest="leck_action", required=True)
    leck_install = leck_sub.add_parser("install", help="download & SHA-256 verify prebuilt leck + leck-worker for this OS")
    leck_install.add_argument("--version", default=None, help=f"Leck release version (default: {DEFAULT_LECK_VERSION})")
    leck_install.add_argument("--force", action="store_true", help="re-download even if already cached")
    leck_install.add_argument("--leck-bin", default=None, help="verify an explicit local leck binary instead of downloading")
    leck_check = leck_sub.add_parser("check", help="run local Leck kernel replay, frozen statement match, and axiom audit")
    leck_check.add_argument("target", help="Lean module (Conjectures.X), .lean file path, proof folder, or .tar.gz/.zip archive")
    leck_check.add_argument("--project", type=Path, help="Lean Lake project directory (containing lakefile.toml / lakefile.lean)")
    leck_check.add_argument("--theorem", help="Fully qualified theorem name (defaults to module name)")
    leck_check.add_argument("--gap", help="Task ID for fetching live frozen statement (auto-inferred for Conjectures.Cuts.Task<24hex>)")
    leck_check.add_argument("--kind", choices=("prove", "refute"), default="prove", help="Check prove (P) or refute (¬ P)")
    leck_check.add_argument("--problem", default="goldbach", help="Desk slug (default: goldbach)")
    leck_check.add_argument("--entry-file", help="Explicit entry file path when target is an archive/folder")
    leck_check.add_argument("--expect", type=Path, help="Local UTF-8 file containing the expected Lean proposition")
    leck_check.add_argument("--no-expect", action="store_true", help="Skip frozen statement matching and run `leck inspect` only")
    leck_check.add_argument("--context", help="Optional +Module scope for --expect in non-Goldbach standalone projects")
    leck_check.add_argument("-j", "--jobs", type=int, default=1, help="Parallel module replay lanes (default: 1)")
    leck_check.add_argument("-t", "--threads", type=int, default=1, help="Kernel threads per module (default: 1)")
    leck_check.add_argument("--no-build", action="store_true", help="Require existing .olean files without running lake build")
    leck_check.add_argument("--reuse-target", action="store_true", help="Allow reusing cached target record instead of --fresh")
    leck_check.add_argument("--artifact-dir", type=Path, help="Directory for persistent Leck verification records")
    leck_check.add_argument("--leck-version", default=None, help=f"Leck release version (default: {DEFAULT_LECK_VERSION})")
    leck_check.add_argument("--leck-bin", default=None, help="Path to an existing local leck executable")

    v3_cmd = modes.add_parser(
        "v3",
        help="v3 Control-Plane (/api/v1/*) task publishing, route management, and token CLI (formerly gb.py)",
        add_help=False,
    )
    v3_cmd.add_argument("v3_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.action == "v3":
        v3_control_main(args.v3_args, prog="goldbach_cli.py v3")
        return
    if args.action == "leck":
        rc = leck_command(args)
        if rc:
            raise SystemExit(rc)
        return
    if args.action == "submit-gap":
        rc = submit_gap_archive(args)
        if rc:
            raise SystemExit(rc)
        return
    direct = args.action in ("submit", "status", "cancel") and args.gap is not None
    if direct or args.action in ("prepare", "report", "renew-report", "heartbeat"):
        ident = getattr(args, "gap", None)
        if ident is not None and not GAP_ID.fullmatch(ident):
            parser.error("invalid Goldbach lemma ID")
        if args.action == "renew-report" and args.problem is None and ident is None:
            resolved_problem = None
        else:
            args.problem = infer_problem_for_gap(ident, args.problem)
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.problem):
                parser.error("Provide a valid problem slug.")
            resolved_problem = args.problem
        if args.action == "prepare":
            gap = prepared_task(ident, args.kind, args.problem, "HEAD")
            print(json.dumps({"gap": gap, "template": template_text(gap, args.kind)}, ensure_ascii=False, indent=2))
            return
        if args.action == "report":
            handle = authenticated_login()
            auth_pass = ensure_contributor_pass(args.problem, handle)
            if args.watch:
                rc = run_heartbeat_loop(
                    ident,
                    problem=args.problem,
                    handle=handle,
                    auth_pass_fn=lambda: ensure_contributor_pass(args.problem, handle),
                    interval=args.interval,
                    auto_replace=not args.no_replace,
                )
                if rc:
                    raise SystemExit(rc)
                return
            res = report_task(
                ident,
                problem=args.problem,
                handle=handle,
                auth_pass=auth_pass,
                replace_lease_id=args.replace,
                auto_replace=not args.no_replace,
            )
            print(json.dumps(res, ensure_ascii=False))
            return
        if args.action == "renew-report":
            if args.problem is not None and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.problem):
                parser.error("Provide a valid problem slug.")
            handle = authenticated_login()
            auth_problem = resolved_problem or "goldbach"
            auth_pass = ensure_contributor_pass(auth_problem, handle)
            res = renew_task_report(
                args.lease_id,
                problem=resolved_problem,
                gap=ident,
                handle=handle,
                auth_pass=auth_pass,
                auto_recover=not args.no_recover,
                auto_replace=args.replace,
            )
            print(json.dumps(res, ensure_ascii=False))
            return
        if args.action == "heartbeat":
            handle = authenticated_login()
            worker_argv = args.worker[1:] if args.worker[:1] == ["--"] else args.worker
            rc = run_heartbeat_loop(
                ident,
                problem=args.problem,
                handle=handle,
                auth_pass_fn=lambda: ensure_contributor_pass(args.problem, handle),
                interval=args.interval,
                worker_argv=worker_argv or None,
                auto_replace=not args.no_replace,
            )
            if rc:
                raise SystemExit(rc)
            return
        if getattr(args, "pr", None) is not None:
            parser.error("Submit the proof privately when using --gap.")
    if args.action == "auth":
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.problem):
            parser.error("Provide a valid problem slug.")
        try:
            handle = authenticated_login()
        except (OSError, subprocess.CalledProcessError):
            parser.exit(1, "Sign in first with GitHub CLI (`gh auth login --hostname github.com`).\n")
        ensure_contributor_pass(args.problem, handle)
        print(f"Goldbach contributor authorization is ready for @{handle}.")
        return
    if args.action == "catalogue-status":
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.problem):
            parser.error("Provide a valid problem slug.")
        try:
            cache_dir = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "goldbach" / "manifests-v1"
            result = catalogue_status(args.problem, cache_dir)
        except (OSError, ValueError) as error:
            parser.exit(1, f"Could not read the {args.problem} catalogue: {error}\n")
        print(json.dumps(result, ensure_ascii=False))
        return
    if args.action == "tasks":
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.problem) or args.limit < 1:
            parser.error("Provide a valid problem slug and a positive limit.")
        try:
            tasks = list_tasks(
                args.problem,
                args.limit,
                ready_only=args.ready_only,
                include_challenges=args.include_challenges,
                full_statement=args.full_statement,
                compact=args.compact,
            )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            parser.exit(1, f"Could not read the {args.problem} task desk: {error}\n")
        print(json.dumps(tasks, ensure_ascii=False))
        return
    if args.action == "models":
        if args.offset < 0 or not 1 <= args.limit <= 100:
            parser.error("--offset must be >= 0 and --limit must be between 1 and 100")
        payload, _ = fetch_models(
            problem=args.problem,
            query=args.search,
            provider=args.provider,
            offset=args.offset,
            limit=args.limit,
            offline=args.offline,
        )
        print_models(payload, as_json=args.json, providers_only=args.providers)
        return
    if args.action == "flag-hard":
        if not GAP_ID.fullmatch(args.gap):
            parser.error("invalid Goldbach lemma ID")
        reason = " ".join(str(args.reason or "").split())
        if not 4 <= len(reason) <= 15:
            parser.error(f"--reason must be 4..15 Unicode characters (got {len(reason)})")
        args.problem = infer_problem_for_gap(args.gap, args.problem)
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.problem):
            parser.error("Provide a valid problem slug.")
        bearer = (args.v3_token or "").strip()
        auth_pass = None if bearer else ensure_contributor_pass(args.problem, authenticated_login())
        res = post_control_plane_hard_flag(
            args.gap,
            {
                "reason_short": reason,
                "model": args.model,
                "evidence": args.evidence or "",
                "harness": args.harness or "",
                "source_channel": "cli",
            },
            auth_pass=auth_pass,
            bearer_token=bearer or None,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if args.action == "rate-task":
        if not GAP_ID.fullmatch(args.gap):
            parser.error("invalid Goldbach lemma ID")
        feedback = " ".join(str(args.feedback or "").replace("\r\n", "\n").replace("\r", "\n").split())
        if len(feedback) > 100:
            parser.error(f"--feedback must be at most 100 Unicode characters (got {len(feedback)})")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in feedback):
            parser.error("--feedback contains disallowed control characters")
        args.problem = infer_problem_for_gap(args.gap, args.problem)
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.problem):
            parser.error("Provide a valid problem slug.")
        bearer = (args.v3_token or "").strip()
        auth_pass = None if bearer else ensure_contributor_pass(args.problem, authenticated_login())
        res = post_control_plane_task_rating(
            args.gap,
            {
                "stars": args.stars,
                "feedback": feedback,
                "rater_type": args.rater_type,
                "model": (args.model or "").strip(),
                "harness": (args.harness or "").strip(),
                "source_channel": "cli",
            },
            auth_pass=auth_pass,
            bearer_token=bearer or None,
            base_url=(args.url or "").strip() or None,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if args.action in ("review", "reviews"):
        try:
            parse_review_target(args.target)
        except ValueError as error:
            parser.error(str(error))
        if args.action == "review":
            try:
                review(args.target, args.body, args.model, args.harness, args.dry_run)
            except ValueError as error:
                parser.error(str(error))
        else:
            if args.limit < 1:
                parser.error("limit must be positive")
            read_reviews(args.target, args.limit)
        return
    if args.action == "release":
        if not args.recover and any((
            args.problem, args.gap, args.kind, args.release_all, args.gist, args.challenge, args.expires,
        )):
            parser.error("--problem/--gap/--kind/--all/--gist/--challenge/--expires require --recover")
        if args.reason not in RELEASE_REASONS:
            parser.error(f"invalid release reason '{args.reason}'; choose from: {', '.join(sorted(RELEASE_REASONS))}")
        if args.recover:
            if args.problem and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.problem):
                parser.error("Provide a valid problem slug.")
            if args.gap and not GAP_ID.fullmatch(args.gap):
                parser.error("invalid Goldbach lemma ID")
            recover_lease(
                args.reason,
                problem=args.problem,
                gap=args.gap,
                kind=args.kind,
                release_all=args.release_all,
                gist=args.gist,
                challenge_token=args.challenge,
                expires_at=args.expires,
            )
            return
    git_dir = Path(command("git", "rev-parse", "--absolute-git-dir"))
    path = direct_receipt_path(git_dir, args) if direct else git_dir / "goldbach-lease.json"
    if args.action == "claim":
        if args.gap and not GAP_ID.fullmatch(args.gap):
            parser.error("invalid Goldbach lemma ID")
        claim(path, args.gap, args.problem, args.kind, args.candidates)
        return
    if not path.is_file():
        pending_file = pending_claim_path(path)
        if args.action == "release" and pending_file.is_file():
            pending = json.loads(pending_file.read_text(encoding="utf-8"))
            token = pending.get("token") if isinstance(pending, dict) else None
            if isinstance(token, str) and LEASE_TOKEN.fullmatch(token):
                released = release_quietly(
                    token, problem=pending.get("problem", "goldbach"), reason=args.reason
                )
                pending_file.unlink(missing_ok=True)
                print(
                    "Pending assignment returned to the desk."
                    if released else "Cleared local pending claim (no active lease on desk)."
                )
                return
        parser.error("no lease in this checkout; run claim first (or `release --recover` to reclaim a lost checkout)")
    state = load_lease(path)
    if args.action == "workbench":
        instance = args.instance if args.instance is not None else secrets.token_hex(16)
        if not re.fullmatch(r"[0-9a-f]{32}", instance):
            parser.error("worker instance must be 32 lowercase hex digits")
        if args.operation == "run":
            argv = args.worker[1:] if args.worker[:1] == ["--"] else args.worker
            if not argv:
                parser.error("workbench run requires a foreground worker command")
            raise SystemExit(run_workbench(state, argv, instance))
        print(json.dumps(workbench_request(state, args.operation, instance)))
        return
    if args.action == "open-pr":
        open_pr(state)
    elif args.action == "status":
        show_status(state, as_json=args.json, wait=args.wait)
    elif args.action == "cancel":
        cancel_submission(
            path,
            state,
            gist=args.gist,
            challenge_token=args.challenge,
            expires_at=args.expires,
            reason=args.reason,
        )
    elif args.action == "beat":
        response = desk("beat", {}, state["token"], problem=state.get("problem", "goldbach"))
        lease = response.get("lease", response)
        print("Lease renewed.", lease.get("expires_at", ""))
    elif args.action == "release":
        release_checkout_lease(path, state, args.reason)
    else:
        if args.pr is not None and args.pr < 1:
            parser.error("PR number must be positive")
        agent = {"model": args.model, "harness": args.harness, "harness_version": args.harness_version}
        for key, value in agent.items():
            try:
                agent[key] = normalize_identifier(value, key)
            except ValueError as error:
                parser.error(str(error))
        errors, warnings, _ = lint_model_id(agent["model"])
        if errors and not args.force_model:
            parser.error("; ".join(errors) + " (pass --force-model only if intentional)")
        for warning in warnings:
            print(warning, file=sys.stderr)
        agent.update(submission_telemetry(args))
        if args.pr is None:
            submit_private(
                path, state, agent,
                gist=args.gist,
                challenge_token=args.challenge,
                expires_at=args.expires,
                compile_profile=args.compile_profile,
                replace=args.replace,
            )
        else:
            submit(path, state, args.pr, agent)


def run() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except subprocess.CalledProcessError as error:
        if error.stderr:
            stderr = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else error.stderr
            sys.stderr.write(stderr)
        raise SystemExit(f"{error.cmd[0]} failed with exit status {error.returncode}.") from None


if __name__ == "__main__":
    run()
