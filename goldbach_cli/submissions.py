"""任务认领、PR 创建、保密直传提交与核验进度轮询主流程。

【设计意图】
聚焦贡献者核心作业闭环（`claim` → `submit` → `status`），通过显式导入复用底层的认证、静态守卫和模板能力，避免脚本膨胀失控。

【核心实现】
- `claim()`：兼容传统租约领取（单题/多候选 `--candidates`、正向/证伪/拆题类型），创建隔离分支并写入模板。
- `submit_private()` / `submit()` / `open_pr()`：支持无租约直传（`submit --gap ID` → `/api/desk/submit-direct`）、纯源码保密直传，以及传统 PR 提交。
- `poll_status()` / `show_status()`：带指数退避重试的核验进度查询，支持 `--gap ID` 查询直传回执、共享奖池与最终个人分得份额。
"""

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .config import (
    LEASE_TOKEN,
    REPO,
    SITE,
    TELEMETRY_FIELDS,
    check_lease_site,
    _RETRYABLE_STATUS,
    authenticated_login,
    cli_command,
    command,
    current_branch,
    pending_claim_path,
    save,
)
from .direct_submission import register_direct
from .http_auth import (
    DeskRefusal,
    desk,
    ensure_contributor_pass,
    forget_user_lease,
    load_cached_contributor_pass,
    record_user_lease,
    release_quietly,
)
from .lean_guard import (
    install_pre_push_hook,
    read_submission_sources,
    upload_private_bundle,
    write_bundle_gzip,
)
from .catalogue import matching_task, write_template


def _worktree_only_modified_path(line, index):
    """Extract path from an unstaged worktree modification line, handling `command().strip()` on line 0."""
    if len(line) >= 4 and line[:3] == " M ":
        rel = line[3:]
    elif index == 0 and len(line) >= 3 and line[:2] == "M " and line[2] != " ":
        # `config.command()` strips the leading space on the first porcelain line:
        # unstaged `" M path"` becomes `"M path"`, while staged `"M  path"` keeps two spaces.
        rel = line[2:]
    else:
        return None
    if rel.startswith('"') and rel.endswith('"'):
        try:
            rel = json.loads(rel)
        except ValueError:
            pass
    return rel


def _head_case_colliding_paths():
    """Return paths tracked in HEAD that collide case-insensitively with another path in HEAD."""
    try:
        raw = command("git", "ls-tree", "-r", "--name-only", "HEAD")
    except (FileNotFoundError, KeyError, subprocess.CalledProcessError):
        return set()
    by_folded: dict[str, list[str]] = {}
    for line in raw.splitlines():
        if not line:
            continue
        by_folded.setdefault(line.casefold(), []).append(line)
    colliding = set()
    for group in by_folded.values():
        if len(group) > 1:
            colliding.update(group)
    return colliding


def _real_dirty_status_lines(*, protected_entry=None):
    """Filter benign worktree-only case-collision artifacts already present in HEAD.

    On case-insensitive filesystems (Windows/macOS), cloning a repository whose HEAD
    already contains two paths differing only in letter case leaves ` M <path>` in
    `git status --porcelain`. Only ignore such unstaged worktree modifications when
    they are pre-existing HEAD collisions and outside the current submission target.
    """
    dirty = command("git", "status", "--porcelain", "--untracked-files=all")
    if not dirty:
        return [], []
    lines = dirty.splitlines()
    candidates = [_worktree_only_modified_path(line, idx) for idx, line in enumerate(lines)]
    # Fast path: only inspect HEAD tree if any line is an unstaged worktree modification.
    if not any(candidates):
        return lines, []
    colliding = _head_case_colliding_paths()
    if not colliding:
        return lines, []
    protected_prefix = (
        protected_entry.removesuffix(".lean") + "/"
        if isinstance(protected_entry, str) and protected_entry.endswith(".lean")
        else None
    )
    real_dirty = []
    ignored = []
    for line, rel in zip(lines, candidates):
        if rel is not None:
            touches_target = bool(
                protected_entry
                and (rel == protected_entry or (protected_prefix and rel.startswith(protected_prefix)))
            )
            if rel in colliding and not touches_target:
                ignored.append(rel)
                continue
        real_dirty.append(line)
    return real_dirty, ignored


def claim(path, requested, problem, kind="prove", candidates=None):
    if candidates and (requested or len(candidates) > 32):
        raise SystemExit("Use either one explicit gap or up to 32 candidates.")
    if path.exists():
        raise SystemExit("This checkout already has a task. Finish it or use a fresh checkout.")
    lines, ignored_collisions = _real_dirty_status_lines()
    if ignored_collisions:
        print(
            f"Note: ignored {len(ignored_collisions)} case-insensitive checkout artifact(s) already present in HEAD.",
            file=sys.stderr,
        )
    if lines:
        shown = "\n".join("  " + line for line in lines[:10])
        rest = "" if len(lines) <= 10 else f"\n  … and {len(lines) - 10} more"
        raise SystemExit(
            "claim needs a clean worktree.\n"
            f"git status --porcelain reports:\n{shown}{rest}\n"
            "Commit, stash (-u), or delete these paths and retry; a released claim leaves its "
            "generated stub behind, so check `git status` for an untracked Task*.lean first."
        )
    base = command("git", "rev-parse", "HEAD")
    if problem not in (None, "goldbach") or (requested and not requested.startswith("L-goldbach-")):
        problems = json.loads(command("git", "show", f"{base}:research/problems.json"))
        if problem is None:
            generated = re.fullmatch(r"L-([a-z0-9]+(?:-[a-z0-9]+)*)-cut-[0-9a-f]{24}", requested or "")
            problem = generated[1] if generated else next((slug for slug, config in problems.items()
                            if any(task["id"] == requested for task in config["gaps"])), None)
            if problem is None and requested:
                problem = next((slug for slug in sorted(problems.keys(), key=len, reverse=True)
                                if requested.startswith(f"L-{slug}-")), "goldbach")
            problem = problem or "goldbach"
        # Dynamic desks may be newer than research/problems.json. The Desk
        # checks existence and matching_task still validates each target.
    problem = problem or "goldbach"
    registry = (json.loads(command("git", "show", f"{base}:research/gaps.json"))
                if problem == "goldbach" else problems.get(problem, {"gaps": []}))
    handle = authenticated_login()
    pending_file = pending_claim_path(path)
    token = None
    if pending_file.is_file():
        try:
            pending = json.loads(pending_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pending = {}
        check_lease_site(pending)
        old_token = pending.get("token") if isinstance(pending, dict) else None
        if isinstance(old_token, str) and LEASE_TOKEN.fullmatch(old_token):
            same_request = (
                str(pending.get("handle", "")).casefold() == handle.casefold()
                and pending.get("problem", "goldbach") == problem
                and pending.get("candidates") == candidates
                and pending.get("gap") == requested
                and pending.get("kind", "prove") == kind
            )
            if same_request:
                token = old_token
            else:
                release_quietly(old_token, problem=pending.get("problem", "goldbach"))
                pending_file.unlink(missing_ok=True)
    if token is None:
        token = secrets.token_urlsafe(32)
        save(pending_file, {
            "token": token, "site": SITE, "handle": handle, "problem": problem, "gap": requested, "kind": kind, "candidates": candidates,
        })
    record_user_lease(token, handle=handle, problem=problem, gap=requested, kind=kind)
    request = {"handle": handle, "kind": kind, "token": token}
    if candidates:
        request["candidates"] = candidates
    if requested:
        request["gap"] = requested
    cached_auth = load_cached_contributor_pass(handle)
    try:
        response = desk("claim", request, problem=problem, auth_pass=cached_auth)
    except DeskRefusal as refusal:
        if 400 <= refusal.status < 500:
            pending_file.unlink(missing_ok=True)
            forget_user_lease(token)
        if refusal.reason == "handle_already_active":
            recover_cmd = f"{cli_command()} release --recover"
            if problem != "goldbach":
                recover_cmd += f" --problem {problem}"
            raise DeskRefusal(
                "claim", refusal.status, refusal.reason,
                hint=f"if an unsubmitted claim timed out or lost its checkout, run `{recover_cmd}`",
                details=refusal.details,
            ) from None
        raise
    gap = response["gap"]
    lease = response["lease"]
    expected = next((item for item in registry["gaps"] if item["id"] == gap["id"]), None)
    if (response.get("kind", "prove") != kind or (requested and requested != gap["id"])
            or (candidates and gap["id"] not in candidates)
            or not matching_task(gap, expected, kind, problem)):
        desk("release", {"reason": "superseded"}, lease["token"], problem=problem)
        forget_user_lease(lease["token"])
        pending_file.unlink(missing_ok=True)
        raise SystemExit("The desk and this checkout disagree. Clone the current default branch and retry.")

    branch = f"goldbach/{gap['id']}/{secrets.token_hex(4)}"
    state = {
        "base": base, "site": SITE, "branch": branch, "handle": handle, "gap": gap, "kind": kind,
        "token": lease["token"], "problem": problem, "route_id": response.get("route_id"),
    }
    try:
        save(path, state)
        record_user_lease(lease["token"], handle=handle, problem=problem, gap=gap["id"], kind=kind)
        pending_file.unlink(missing_ok=True)
        subprocess.run(["git", "switch", "-c", branch], check=True)
        install_pre_push_hook(path.parent)
        if kind != "prove" or expected is None:
            write_template(gap, kind)
    except (OSError, subprocess.CalledProcessError):
        desk("release", {"reason": "other"}, lease["token"], problem=problem)
        forget_user_lease(lease["token"])
        pending_file.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        raise
    cli = cli_command()
    print(json.dumps({
        "gap": gap,
        "kind": kind,
        "route_id": state["route_id"],
        "active_claims": response.get("active_claims"),
        "pending_verifications": response.get("pending_verifications"),
        "discussion": response.get("discussion"),
        "branch": branch,
        "handle": handle,
        "expires_at": lease["expires_at"],
        "submission": {
            "lookup_models": f"{cli} models --provider <provider> [--search <keyword>]",
            "list_providers": f"{cli} models --providers",
            "local_check_setup": (
                "cd lean && lake env lean --version && lake exe cache get "
                "(install elan first if missing; NEVER run `lake update`; "
                "recommended for fast local `lake build` iteration)"
            ),
            "command": (f"{cli} submit --model <MODEL_ID> --harness <HARNESS> --harness-version <VERSION> "
                        "--token-usage <TOKENS> --task-time-ms <MS>"),
            "usage": "Report cumulative task tokens and solve time, including retries. Use unknown only if unavailable; never guess.",
            "status_command": f"{cli} status",
            "confidential": (
                "Do NOT push the proof branch or open a PR; `submit` uploads your proof source privately "
                "for Goldbach CI v4 verification and publishes to GitHub main automatically only after authoritative ACCEPTED verification."
            ),
            "guard_and_ban_rules": (
                "No string quotes (\"), guillemets, a%b (use Nat.mod a b), native_decide/bv_decide, "
                "non-@[simp] attributes, or non-limit set_option anywhere in the .lean file (including comments). "
                "sorryAx, illegal axioms, or source tampering are prohibited. Resource limits are "
                "90 min dependency compilation, 120 min source compilation (180 min for GRH), "
                "120 min kernel replay (180 min for GRH), 360 min hard job ceiling (480 min for GRH), "
                "and 32 GiB RAM (64 GiB for GRH); anomalies are logged for audit "
                "with private diagnostics returned and confirmed abuse is banned manually by GitHub UID."
            ),
            "model_rules": (
                "Report a clean canonical model ID (e.g. gpt-6.2-sol, claude-opus-5-5, deepseek-v4.1-flash, glm-5.4); "
                "omit proxy/UUID prefixes, :free tags, harness names, nicknames, and reasoning effort. Use unknown if unavailable."
            ),
        },
    }, ensure_ascii=False, indent=2))


def open_pr(state):
    problem, route, gap = state["problem"], state.get("route_id"), state["gap"]["id"]
    if not route or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", route):
        raise SystemExit("This lease predates route receipts. Open the PR manually and submit its number as usual.")
    branch = current_branch()
    handle = authenticated_login()
    if branch != state["branch"] or handle.casefold() != state["handle"].casefold():
        raise SystemExit("Use the checkout and GitHub account that claimed this task.")
    head = branch if handle.casefold() == REPO.split("/")[0].casefold() else f"{handle}:{branch}"
    # gh resolves an existing PR by head and base before creating another.
    matches = json.loads(command("gh", "pr", "list", "--repo", REPO, "--base", "main",
                                 "--head", branch, "--state", "open", "--json", "url,headRepositoryOwner"))
    for pr in matches:
        if pr["headRepositoryOwner"]["login"].casefold() == handle.casefold():
            print(pr["url"])
            return
    kind = state.get("kind", "prove")
    title = f"[{problem}/{route}] {kind.title()} {gap}"
    body = f"Problem: {problem}\nRoute: {route}\nLemma: {gap}\nFile: {state['gap']['file']}\n"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "proof-pr.md"
        path.write_text(body, encoding="utf-8")
        subprocess.run(["gh", "pr", "create", "--repo", REPO, "--base", "main", "--head", head,
                        "--title", title, "--body-file", str(path)], check=True)


def _retry_agent(state, head, agent):
    if agent is None or state.get("submitted_head") != head:
        return agent
    saved = state.get("agent") or {}
    return {**{key: saved[key] for key in TELEMETRY_FIELDS if key in saved}, **agent}


def _same_agent(saved, agent):
    # A pre-v1 receipt omitted unknown counters. Upgrading the CLI must not
    # force a replacement when replaying the same metadata as explicit nulls.
    if isinstance(saved, dict) and "usage_version" not in saved and agent and agent.get("usage_version") == 1:
        saved = {"usage_version": 1, "token_usage": None, "task_time_ms": None, **saved}
    return saved == agent


def submit_private(
    path,
    state,
    agent,
    *,
    gist=None,
    challenge_token=None,
    expires_at=None,
    compile_profile="auto",
    replace=False,
    dry_run=False,
    leck=False,
    leck_project=None,
    leck_jobs=1,
    leck_threads=1,
    leck_no_build=False,
    leck_version=None,
    leck_bin=None,
):
    problem = state.get("problem", "goldbach")
    status_args = ["status"]
    if state.get("direct"):
        status_args.extend(["--gap", state["gap"]["id"], "--kind", state["kind"], "--problem", problem])
    status_command = cli_command(*status_args)
    if current_branch() != state["branch"]:
        raise SystemExit(f"Switch to the task branch {state['branch']} before submitting.")
    if not dry_run:
        handle = authenticated_login()
        if handle.casefold() != state["handle"].casefold():
            raise SystemExit("Use the same GitHub account that claimed this assignment.")
    dirty_lines, ignored_collisions = _real_dirty_status_lines(protected_entry=state["gap"].get("file"))
    if ignored_collisions:
        print(
            f"Note: ignored {len(ignored_collisions)} case-insensitive checkout artifact(s) already present in HEAD.",
            file=sys.stderr,
        )
    if dirty_lines:
        raise SystemExit("Commit the assigned proof file and leave the task checkout clean.")
    head = command("git", "rev-parse", "HEAD")
    repo_root = Path(command("git", "rev-parse", "--show-toplevel"))
    sources = read_submission_sources(repo_root, state["base"], head, state["gap"], state.get("kind", "prove"))
    lean_bytes = sources[state["gap"]["file"]]
    files = []
    if len(sources) > 1:
        files = [{"path": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
                 for name, data in sources.items()]
        canonical = json.dumps(files, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        source_sha256 = hashlib.sha256(canonical).hexdigest()
    else:
        source_sha256 = hashlib.sha256(lean_bytes).hexdigest()

    leck_res = None
    if leck:
        from .leck_preflight import find_lean_project, run_leck_preflight

        lean_dir = Path(leck_project) if leck_project else find_lean_project(repo_root)
        if lean_dir is None:
            raise SystemExit(
                "--leck requires a Lean Lake project (lakefile.toml / lakefile.lean). "
                "Run from inside the proof repo or pass --project <path/to/lean>."
            )
        module = state["gap"]["module"]
        extra_mods = [p.removeprefix("lean/").removesuffix(".lean").replace("/", ".") for p in sources]
        leck_res = run_leck_preflight(
            lean_dir=lean_dir,
            module=module,
            theorem=module,
            expected_statement=state["gap"].get("statement"),
            kind=state.get("kind", "prove"),
            jobs=int(leck_jobs or 1),
            threads=int(leck_threads or 1),
            fresh=True,
            no_build=bool(leck_no_build),
            leck_version=leck_version,
            leck_bin=leck_bin,
            extra_modules=extra_mods,
            expected_source_files=sources,
        )
        if not leck_res.get("ok"):
            print(json.dumps({
                "dry_run": bool(dry_run),
                "preflight": "FAIL",
                "gap": state["gap"]["id"],
                "kind": state.get("kind", "prove"),
                "module": module,
                "entry_file": state["gap"]["file"],
                "file_count": len(sources),
                "source_sha256": source_sha256,
                "leck": leck_res,
            }, ensure_ascii=False, indent=2))
            raise SystemExit(1)

    if dry_run:
        out = {
            "dry_run": True,
            "preflight": "PASS",
            "gap": state["gap"]["id"],
            "kind": state.get("kind", "prove"),
            "module": state["gap"].get("module"),
            "entry_file": state["gap"]["file"],
            "file_count": len(sources),
            "uncompressed_bytes": sum(len(data) for data in sources.values()),
            "source_sha256": source_sha256,
        }
        if leck_res is not None:
            out["leck"] = leck_res
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    existing_req = state.get("requested")
    profile_changed = state.get("compile_profile", "auto") != (compile_profile or "auto")
    wants_replace = bool(replace) or profile_changed or bool(state.get("cancelled"))
    agent = _retry_agent(state, head, agent)
    if state.get("submitted_head") == head and not _same_agent(state.get("agent"), agent) and not wants_replace:
        raise SystemExit("Agent metadata is frozen for this submitted commit; retry with the same values (or pass --replace).")
    if (
        isinstance(existing_req, dict)
        and existing_req.get("pr") == 0
        and existing_req.get("head") == head
        and existing_req.get("uploaded") is True
        and not wants_replace
    ):
        print(f"Confidential verification already requested (submission {existing_req['submission_id'][:12]}).")
        print("Check progress with: " + status_command)
        return

    auth_pass = None
    if state.get("direct") or not os.environ.get("GOLDBACH_FLEET_FILE"):
        auth_pass = ensure_contributor_pass(
            problem, state["handle"],
            gist=gist, challenge_token=challenge_token, expires_at=expires_at,
        )

    with tempfile.TemporaryDirectory(prefix="goldbach-bundle-") as temp_dir:
        temp_root = Path(temp_dir)

        body = {
            "source_sha256": source_sha256,
            "kproof_sha256": None,
            "agent": agent,
        }
        if compile_profile and compile_profile != "auto":
            body["compile_profile"] = compile_profile
        if files:
            body["files"] = files
        if state.get("direct"):
            gap = state["gap"]
            body.update(
                gap=gap["id"],
                kind=state["kind"],
                module=gap["module"],
                statement_sha256=hashlib.sha256(gap["statement"].encode()).hexdigest(),
            )
            if state["kind"] == "cut":
                body["cut_id"] = gap["module"][-24:]
            token, receipt = register_direct(
                path, state, body, problem=problem, handle=handle,
                replace=wants_replace or (isinstance(existing_req, dict) and existing_req.get("uploaded") is True),
                register=lambda key: desk("submit-direct", body, key, problem=problem, auth_pass=auth_pass),
            )
            state["token"] = token
            state.pop("pending_direct", None)
        else:
            try:
                receipt = desk("submit", body, state["token"], problem=problem, auth_pass=auth_pass)
            except DeskRefusal as refusal:
                prev_sub = (state.get("requested") or {}).get("submission_id")
                if refusal.reason == "lease_already_submitted" and (replace or head != state.get("submitted_head") or profile_changed):
                    desk(
                        "cancel",
                        {"gap": state["gap"]["id"], "reason": "superseded"},
                        state["token"],
                        problem=problem,
                        auth_pass=auth_pass,
                    )
                elif refusal.reason != "lease_completed" or not prev_sub:
                    raise
                retry_token = state.get("pending_token")
                if not isinstance(retry_token, str) or not LEASE_TOKEN.fullmatch(retry_token):
                    retry_token = secrets.token_urlsafe(32)
                    state["pending_token"] = retry_token
                    save(path, state)
                claim_req = {
                    "handle": state["handle"],
                    "gap": state["gap"]["id"],
                    "kind": state.get("kind", "prove"),
                    "token": retry_token,
                }
                if state.get("kind", "prove") != "prove" and prev_sub:
                    claim_req["retry_head"] = prev_sub
                try:
                    current = desk("claim", claim_req, problem=problem, auth_pass=auth_pass)
                except DeskRefusal as claim_err:
                    if 400 <= claim_err.status < 500:
                        state.pop("pending_token", None)
                        save(path, state)
                    raise
                token = current["lease"]["token"]
                if any(current["gap"].get(k) != state["gap"].get(k) for k in ("id", "module", "file", "statement", "imports")):
                    desk("release", {"reason": "superseded"}, token, problem=problem)
                    state.pop("pending_token", None)
                    save(path, state)
                    raise SystemExit("The published lemma changed. Start again from the current default branch.") from None
                state.pop("pending_token", None)
                state.pop("cancelled", None)
                state["token"] = token
                record_user_lease(token, handle=state["handle"], problem=problem, gap=state["gap"]["id"], kind=state.get("kind", "prove"))
                save(path, state)
                receipt = desk("submit", body, token, problem=problem, auth_pass=auth_pass)

        submission_id = receipt["submission_id"]
        state.update(
            submitted_head=head,
            agent=agent,
            compile_profile=compile_profile or "auto",
            requested={"pr": 0, "submission_id": submission_id, "head": head, "uploaded": bool(receipt.get("already_received"))},
        )
        state.pop("cancelled", None)
        save(path, state)

        if receipt.get("already_received"):
            print(f"Verification already received submission {submission_id}. Check progress with {status_command}")
            return

        bundle_gz = temp_root / "submission.bundle.gz"
        write_bundle_gzip(bundle_gz, lean_bytes, files=files, sources=sources)
        upload_private_bundle(receipt["upload_url"], receipt["upload_ticket"], bundle_gz)

    state["requested"]["uploaded"] = True
    save(path, state)
    lane = "Goldbach CI"
    print(json.dumps({
        "submitted": True,
        "confidential": True,
        "gap": state["gap"]["id"],
        "submission_id": submission_id,
        "points_locked": receipt.get("points"),
        "compile_profile": compile_profile or "auto",
        "queue": lane,
        "strikes": receipt.get("strikes", 0),
        "next": status_command,
    }, ensure_ascii=False, indent=2))


def poll_status(state, *, attempts=2, delay=10):
    """Fetch /status, riding out transient desk outages instead of dropping the wait."""
    problem = state.get("problem", "goldbach")
    for attempt in range(1, attempts + 1):
        try:
            return desk("status", {}, state["token"], problem=problem)
        except DeskRefusal as refusal:
            if refusal.status not in _RETRYABLE_STATUS or attempt == attempts:
                raise
            note = str(refusal)
        except SystemExit as failure:  # desk() reports an unreachable host this way
            if attempt == attempts:
                raise
            note = str(failure)
        pause = min(delay * 2 ** (attempt - 1), 120)
        print(f"Note: {note}; retrying in {pause}s", file=sys.stderr)
        time.sleep(pause)


def show_status(state, *, as_json=False, wait=False, poll_seconds=10):
    seen_log = ""
    last_stage = None
    streamed_log = False
    while True:
        info = poll_status(state, attempts=6 if wait else 2)
        terminal = info.get("state") in {"accepted", "rejected", "released", "expired", "error"}
        if wait and not as_json:
            cur_stage = (info.get("state"), info.get("ci_stage"))
            if cur_stage != last_stage:
                stage_txt = f" stage={info['ci_stage']}" if info.get("ci_stage") else ""
                print(f"[{time.strftime('%H:%M:%S')}] state={info.get('state')}{stage_txt}", flush=True)
                last_stage = cur_stage
            cur_log = info.get("ci_log") or ""
            if cur_log and cur_log != seen_log:
                delta = cur_log[len(seen_log):] if cur_log.startswith(seen_log) else cur_log
                if delta.strip():
                    print(delta.rstrip("\n"), flush=True)
                    streamed_log = True
                seen_log = cur_log
        if not wait or terminal:
            break
        time.sleep(max(3, poll_seconds))
    if as_json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    print(f"Task:       {info['gap']} ({info['kind']})")
    state_detail = info.get("verdict") or info.get("release_reason")
    print(f"State:      {info['state']}" + (f" ({state_detail})" if state_detail else ""))
    if info.get("ci_stage"):
        print(f"Stage:      {info['ci_stage']}")
    superseded = "superseded" in (info.get("ci_stage"), info.get("release_reason"))
    released_upload = (
        info.get("state") == "released"
        and info.get("ci_stage") == "submitted_v4"
        and info.get("release_reason") in (None, "", "superseded")
        and info.get("submission_id")
        and not info.get("verdict")
    )
    if released_upload:
        print("No CI verdict in this response. Check status again later for this submission.")
    if info.get("points") is not None:
        quoted = info.get("reward_pool") or superseded or released_upload
        label = "Quoted points" if quoted else "Points"
        print(f"{label}: {info['points']}")
        if superseded and not info.get("account_share"):
            print("This submission was superseded. The quote does not confirm account credit.")
    if pool := info.get("reward_pool"):
        if pool.get("closes_at"):
            print(
                "Shared pool:",
                pool["points"],
                "points; upload cutoff",
                time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(pool["closes_at"])),
            )
        if share := info.get("account_share"):
            print(f"Account credit: {share['numerator']}/{share['denominator']} points")
    if info.get("submission_id"):
        print(f"Submission: {info['submission_id']}")
    if info.get("published_sha"):
        print(f"Published:  https://github.com/{REPO}/commit/{info['published_sha']}")
    if info.get("diagnostic"):
        print(f"Diagnostic: {info['diagnostic']}")
    if info.get("ci_log") and not streamed_log:
        suffix = " (tail)" if info.get("ci_log_truncated") else ""
        print(f"CI Log{suffix}:\n{info['ci_log'].rstrip()}")
    mod = info.get("moderation") or {}
    if mod.get("strikes") or mod.get("banned") or mod.get("ban"):
        print(
            f"Moderation: strikes={mod.get('strikes', 0)}/5, "
            f"throttled={mod.get('throttled', False)}, banned={mod.get('banned', False)}"
        )
        ban = mod.get("ban")
        if isinstance(ban, dict):
            if ban.get("permanent"):
                print("Ban scope:  permanent")
            elif isinstance(ban.get("expires_at"), (int, float)) and ban["expires_at"] > 0:
                until = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(ban["expires_at"]))
                print(f"Ban until:  {until}")
            if ban.get("reason"):
                print(f"Ban reason: {ban['reason']}")


def submit(path, state, number, agent=None):
    problem = state.get("problem", "goldbach")
    if current_branch() != state["branch"]:
        raise SystemExit(f"Switch to the task branch {state['branch']} before submitting.")
    if authenticated_login().casefold() != state["handle"].casefold():
        raise SystemExit("Use the same GitHub account that claimed this assignment.")
    dirty_lines, ignored_collisions = _real_dirty_status_lines(protected_entry=state["gap"].get("file"))
    if ignored_collisions:
        print(
            f"Note: ignored {len(ignored_collisions)} case-insensitive checkout artifact(s) already present in HEAD.",
            file=sys.stderr,
        )
    if dirty_lines:
        raise SystemExit("Commit the assigned proof file and leave the task checkout clean.")
    head = command("git", "rev-parse", "HEAD")
    expected_diff = "A\0" + state["gap"]["file"] + "\0"
    diff = subprocess.check_output(
        ["git", "diff", "--name-status", "-z", state["base"], head, "--"], encoding="utf-8"
    )
    if diff != expected_diff:
        raise SystemExit("The task branch must add exactly the assigned Lean file.")
    pr = json.loads(command("gh", "api", f"repos/{REPO}/pulls/{number}"))
    base = pr["base"]
    if (
        pr["state"] != "open"
        or pr["user"]["login"].casefold() != state["handle"].casefold()
        or pr["head"]["sha"] != head
        or base["repo"]["full_name"].casefold() != REPO.casefold()
        or base["ref"] != base["repo"]["default_branch"]
        or pr["changed_files"] != 1
    ):
        raise SystemExit("The PR must be yours, open, based on the Goldbach default branch, and match this one-file checkout.")
    agent = _retry_agent(state, head, agent)
    if state.get("submitted_head") == head and not _same_agent(state.get("agent"), agent):
        raise SystemExit("Agent metadata is frozen for this submitted head; retry with the same values.")
    if state.get("requested") == {"pr": number, "head": head}:
        print(f"Verification already requested for PR {number} ({head[:12]}).")
        return
    submission = {"pr": number, "head": head}
    if agent is not None:
        submission["agent"] = agent
    try:
        desk("submit", submission, state["token"], problem=problem)
    except DeskRefusal as refusal:
        if refusal.reason != "lease_completed" or state.get("requested", {}).get("pr") != number:
            raise
        # A corrected proof uses a new lease for the same gap and a new head on the same PR.
        retry_token = state.get("pending_token")
        if not isinstance(retry_token, str) or not LEASE_TOKEN.fullmatch(retry_token):
            retry_token = secrets.token_urlsafe(32)
            state["pending_token"] = retry_token
            save(path, state)
        try:
            current = desk("claim", {
                "handle": state["handle"], "gap": state["gap"]["id"],
                "kind": state.get("kind", "prove"), "retry_pr": number, "token": retry_token,
            }, problem=problem)
        except DeskRefusal as refusal:
            if 400 <= refusal.status < 500:
                state.pop("pending_token", None)
                save(path, state)
            raise
        token = current["lease"]["token"]
        if any(current["gap"].get(k) != state["gap"].get(k) for k in ("id", "module", "file", "statement", "imports")):
            desk("release", {"reason": "superseded"}, token, problem=problem)
            state.pop("pending_token", None)
            save(path, state)
            raise SystemExit("The published lemma changed. Start again from the current default branch.") from None
        state.pop("pending_token", None)
        state["token"] = token
        save(path, state)
        desk("submit", submission, token, problem=problem)
    # Persist before posting a comment so a network retry keeps the same attribution.
    state.update(submitted_head=head, agent=agent)
    save(path, state)
    instruction = f"/goldbach-check {state['gap']['id']}"
    subprocess.run(
        ["gh", "pr", "comment", str(number), "--repo", REPO, "--body", instruction],
        check=True,
    )
    state["requested"] = {"pr": number, "head": head}
    save(path, state)
    print(f"Requested authoritative verification for PR {number} ({head[:12]}).")


def cancel_submission(path, state, *, gist=None, challenge_token=None, expires_at=None, reason="abandoned"):
    """Explicitly cancel an in-flight Desk/CI verification for the current checkout receipt or lease."""
    problem = state.get("problem", "goldbach")
    auth_pass = None
    if state.get("direct") or not os.environ.get("GOLDBACH_FLEET_FILE"):
        auth_pass = ensure_contributor_pass(
            problem,
            state["handle"],
            gist=gist,
            challenge_token=challenge_token,
            expires_at=expires_at,
        )
    response = desk(
        "cancel",
        {"gap": state["gap"]["id"], "reason": reason},
        state["token"],
        problem=problem,
        auth_pass=auth_pass,
    )
    state["cancelled"] = True
    state.pop("pending_direct", None)
    save(path, state)
    print(json.dumps(response, indent=2, ensure_ascii=False))
    return response
