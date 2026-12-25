"""自愈式任务心跳报备、本地状态持久化与后台保活循环。

【设计意图】
解决旧版 `report` / `renew-report` 在遇到切题 `409 already_reporting`、短时断网/发版 `503` 或超时 `410 display_lease_inactive` 时直接中断或死循环撞错的问题，同时兼容既有外部循环脚本（仍传入旧 `LEASE_ID` 也能自动映射到最新租约，不中断连续小时累计）。

【核心实现】
- 本地状态持久化（`display-reports-v1.json`，按站点与账号隔离）：记录当前活跃报备与旧 `lease_id -> current_lease_id` 映射。
- `report_task()`：默认支持原子替换（服务端 `replace=True` + 旧服务端 `409 already_reporting -> display-switch` 自动降级），并提供 `--no-replace` 严格模式。
- `renew_task_report()`：自动携带/回溯本地记录的 `gap`，遇 `410` 自动重建并写入旧 ID 别名映射，遇 `409 task_closed` 立即清理本地状态并上抛熔断。
- `run_heartbeat_loop()`：内置自愈保活循环，支持独立 `--watch` / `heartbeat GAP` 及包裹前台 Agent 进程（`heartbeat GAP -- <cmd>`）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable

from . import config
from .config import _RETRYABLE_STATUS, infer_problem_for_gap, save, user_display_report_store_path
from .http_auth import DeskRefusal, desk

MAX_STORED_LEASES = 128
DEFAULT_HEARTBEAT_INTERVAL = 60
MIN_HEARTBEAT_INTERVAL = 15
MAX_HEARTBEAT_INTERVAL = 150


def _positive_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _account_key(handle: str) -> str:
    return f"{config.SITE}|{handle.casefold()}"


def _load_store() -> dict:
    path = user_display_report_store_path()
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_store(data: dict) -> None:
    path = user_display_report_store_path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        save(path, data)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def record_display_report(
    handle: str,
    problem: str,
    gap: str,
    lease_id: int,
    *,
    alias_lease_id: int | None = None,
    now: int | None = None,
) -> None:
    if not handle or not problem or not gap or not _positive_int(lease_id):
        return
    ts = int(time.time()) if now is None else int(now)
    store = _load_store()
    key = _account_key(handle)
    bucket = store.get(key)
    if not isinstance(bucket, dict):
        bucket = {}
    leases = bucket.get("leases")
    if not isinstance(leases, dict):
        leases = {}

    entry = {
        "problem": problem,
        "gap": gap,
        "current_lease_id": lease_id,
        "updated_at": ts,
    }
    leases[str(lease_id)] = dict(entry)
    if _positive_int(alias_lease_id) and alias_lease_id != lease_id:
        leases[str(alias_lease_id)] = dict(entry)
        # Re-point any earlier alias entries that pointed at alias_lease_id for the same task
        # so multi-hop recoveries (id1 -> id2 -> id3) keep resolving id1 -> id3 seamlessly.
        for rec in leases.values():
            if (
                isinstance(rec, dict)
                and rec.get("current_lease_id") == alias_lease_id
                and rec.get("problem") == problem
                and rec.get("gap") == gap
            ):
                rec["current_lease_id"] = lease_id
                rec["updated_at"] = ts

    if len(leases) > MAX_STORED_LEASES:
        ordered = sorted(
            ((k, v) for k, v in leases.items() if isinstance(v, dict)),
            key=lambda item: int(item[1].get("updated_at") or 0),
            reverse=True,
        )[:MAX_STORED_LEASES]
        leases = dict(ordered)

    bucket["active"] = {
        "lease_id": lease_id,
        "problem": problem,
        "gap": gap,
        "updated_at": ts,
    }
    bucket["leases"] = leases
    store[key] = bucket
    _save_store(store)


def forget_display_report(
    handle: str,
    *,
    lease_id: int | None = None,
    problem: str | None = None,
    gap: str | None = None,
) -> None:
    if not handle:
        return
    store = _load_store()
    key = _account_key(handle)
    bucket = store.get(key)
    if not isinstance(bucket, dict):
        return
    changed = False
    active = bucket.get("active")
    if isinstance(active, dict):
        match_id = _positive_int(lease_id) and active.get("lease_id") == lease_id
        match_task = bool(gap) and active.get("gap") == gap and (not problem or active.get("problem") == problem)
        if match_id or match_task:
            bucket.pop("active", None)
            changed = True
    leases = bucket.get("leases")
    if isinstance(leases, dict):
        drop = []
        for k, rec in leases.items():
            if not isinstance(rec, dict):
                drop.append(k)
                continue
            if _positive_int(lease_id) and (k == str(lease_id) or rec.get("current_lease_id") == lease_id):
                drop.append(k)
            elif gap and rec.get("gap") == gap and (not problem or rec.get("problem") == problem):
                drop.append(k)
        for k in drop:
            leases.pop(k, None)
            changed = True
    if changed:
        store[key] = bucket
        _save_store(store)


def lookup_display_report(
    handle: str,
    lease_id: int | None = None,
    *,
    problem: str | None = None,
    gap: str | None = None,
) -> dict | None:
    if not handle:
        return None
    bucket = _load_store().get(_account_key(handle))
    if not isinstance(bucket, dict):
        return None
    if _positive_int(lease_id):
        leases = bucket.get("leases")
        if isinstance(leases, dict):
            rec = leases.get(str(lease_id))
            if isinstance(rec, dict) and isinstance(rec.get("gap"), str) and rec.get("gap"):
                return dict(rec)
        active = bucket.get("active")
        if isinstance(active, dict) and active.get("lease_id") == lease_id and isinstance(active.get("gap"), str):
            return {
                "problem": active.get("problem"),
                "gap": active.get("gap"),
                "current_lease_id": active.get("lease_id"),
                "updated_at": active.get("updated_at"),
            }
        return None
    active = bucket.get("active")
    if not isinstance(active, dict) or not _positive_int(active.get("lease_id")):
        return None
    if problem and active.get("problem") != problem:
        return None
    if gap and active.get("gap") != gap:
        return None
    return {
        "problem": active.get("problem"),
        "gap": active.get("gap"),
        "current_lease_id": active.get("lease_id"),
        "updated_at": active.get("updated_at"),
    }


def report_task(
    gap: str,
    *,
    problem: str,
    handle: str,
    auth_pass: str,
    replace_lease_id: int | None = None,
    auto_replace: bool = True,
) -> dict:
    """Register (or switch to) a task display heartbeat, self-healing 409 conflicts when allowed."""
    if replace_lease_id is not None:
        try:
            res = desk(
                "display-switch",
                {"gap": gap, "lease_id": replace_lease_id},
                problem=problem,
                auth_pass=auth_pass,
            )
        except DeskRefusal as refusal:
            if refusal.status == 409 and refusal.reason == "stale_display_lease":
                return report_task(
                    gap,
                    problem=problem,
                    handle=handle,
                    auth_pass=auth_pass,
                    replace_lease_id=None,
                    auto_replace=auto_replace,
                )
            raise
        record_display_report(handle, problem, res.get("gap") or gap, res["lease_id"])
        return res

    body: dict = {"gap": gap}
    if auto_replace:
        body["replace"] = True
    try:
        res = desk("display-register", body, problem=problem, auth_pass=auth_pass)
    except DeskRefusal as refusal:
        if refusal.status == 409 and refusal.reason == "already_reporting" and auto_replace:
            old_id = refusal.details.get("lease_id")
            if _positive_int(old_id):
                try:
                    res = desk(
                        "display-switch",
                        {"gap": gap, "lease_id": old_id},
                        problem=problem,
                        auth_pass=auth_pass,
                    )
                except DeskRefusal as switch_err:
                    if switch_err.status == 409 and switch_err.reason == "stale_display_lease":
                        res = desk("display-register", body, problem=problem, auth_pass=auth_pass)
                    else:
                        raise
                else:
                    res.setdefault("replaced_lease_id", old_id)
            else:
                raise
        else:
            raise
    record_display_report(handle, problem, res.get("gap") or gap, res["lease_id"])
    return res


def renew_task_report(
    lease_id: int | None = None,
    *,
    problem: str | None = None,
    gap: str | None = None,
    handle: str,
    auth_pass: str,
    auto_recover: bool = True,
    auto_replace: bool = False,
) -> dict:
    """Renew a display lease, transparently remapping recovered IDs and re-registering on 410."""
    saved = lookup_display_report(handle, lease_id, problem=problem, gap=gap)
    known_gap = gap or (saved.get("gap") if saved else None)
    effective_problem = (
        problem
        or (saved.get("problem") if saved else None)
        or infer_problem_for_gap(known_gap, None)
    )

    if lease_id is None:
        if saved and _positive_int(saved.get("current_lease_id")):
            effective_lease_id = saved["current_lease_id"]
        elif known_gap and auto_recover:
            res = report_task(
                known_gap,
                problem=effective_problem,
                handle=handle,
                auth_pass=auth_pass,
                auto_replace=auto_replace,
            )
            res.setdefault("recovered", True)
            return res
        else:
            raise SystemExit(
                "No saved display report found. Run `report <GAP>` first, or pass `renew-report <LEASE_ID> --gap <GAP>`."
            )
    else:
        effective_lease_id = lease_id
        if (
            saved
            and _positive_int(saved.get("current_lease_id"))
            and saved.get("problem") == effective_problem
            and (not known_gap or saved.get("gap") == known_gap)
        ):
            effective_lease_id = saved["current_lease_id"]

    body: dict = {"lease_id": effective_lease_id}
    if auto_recover and known_gap:
        body["gap"] = known_gap
        body["auto_recover"] = True

    try:
        res = desk("display-renew", body, problem=effective_problem, auth_pass=auth_pass)
    except DeskRefusal as refusal:
        if refusal.reason == "task_closed":
            forget_display_report(handle, lease_id=lease_id, problem=effective_problem, gap=known_gap)
            if effective_lease_id != lease_id:
                forget_display_report(handle, lease_id=effective_lease_id, problem=effective_problem, gap=known_gap)
            raise
        if refusal.status == 409 and refusal.reason == "already_reporting":
            if auto_recover and auto_replace and known_gap:
                res = report_task(
                    known_gap,
                    problem=effective_problem,
                    handle=handle,
                    auth_pass=auth_pass,
                    auto_replace=True,
                )
                record_display_report(
                    handle,
                    effective_problem,
                    res.get("gap") or known_gap,
                    res["lease_id"],
                    alias_lease_id=lease_id,
                )
                res["recovered"] = True
                if _positive_int(lease_id):
                    res["previous_lease_id"] = lease_id
                return res
            raise
        if refusal.status == 410 and refusal.reason == "display_lease_inactive" and auto_recover and known_gap:
            reg_body: dict = {"gap": known_gap}
            if auto_replace:
                reg_body["replace"] = True
            try:
                res = desk("display-register", reg_body, problem=effective_problem, auth_pass=auth_pass)
            except DeskRefusal as reg_err:
                if reg_err.reason == "task_closed":
                    forget_display_report(handle, lease_id=lease_id, problem=effective_problem, gap=known_gap)
                    raise
                if reg_err.status == 409 and reg_err.reason == "already_reporting":
                    active_id = reg_err.details.get("lease_id")
                    active_desk = reg_err.details.get("desk")
                    active_gap = reg_err.details.get("gap")
                    if active_desk == effective_problem and active_gap == known_gap and _positive_int(active_id):
                        res = desk(
                            "display-renew",
                            {"lease_id": active_id, "gap": known_gap},
                            problem=effective_problem,
                            auth_pass=auth_pass,
                        )
                    elif auto_replace and _positive_int(active_id):
                        res = report_task(
                            known_gap,
                            problem=effective_problem,
                            handle=handle,
                            auth_pass=auth_pass,
                            replace_lease_id=active_id,
                            auto_replace=True,
                        )
                    else:
                        raise
                else:
                    raise
            record_display_report(
                handle,
                effective_problem,
                res.get("gap") or known_gap,
                res["lease_id"],
                alias_lease_id=lease_id,
            )
            res["recovered"] = True
            if _positive_int(lease_id):
                res["previous_lease_id"] = lease_id
            return res
        raise

    record_display_report(
        handle,
        effective_problem,
        res.get("gap") or known_gap or "",
        res["lease_id"],
        alias_lease_id=lease_id,
    )
    return res


def run_heartbeat_loop(
    gap: str,
    *,
    problem: str,
    handle: str,
    auth_pass_fn: Callable[[], str],
    interval: int = DEFAULT_HEARTBEAT_INTERVAL,
    worker_argv: list[str] | None = None,
    replace_lease_id: int | None = None,
    auto_replace: bool = True,
    max_ticks: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Keep a display report alive with automatic recovery across transient outages and 410s."""
    cadence = max(MIN_HEARTBEAT_INTERVAL, min(MAX_HEARTBEAT_INTERVAL, int(interval)))
    auth_pass = auth_pass_fn()
    worker = subprocess.Popen(worker_argv) if worker_argv else None
    emit_stdout = worker is None
    current_lease_id: int | None = None
    consecutive_errors = 0
    ticks = 0

    def _wait(seconds: float) -> int | None:
        if worker is not None:
            try:
                return worker.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                return None
        sleep_fn(seconds)
        return None

    try:
        while True:
            if worker is not None and worker.poll() is not None:
                return worker.returncode
            if max_ticks is not None and ticks >= max_ticks:
                return worker.wait() if worker is not None else 0

            delay = cadence
            try:
                if current_lease_id is None:
                    res = report_task(
                        gap,
                        problem=problem,
                        handle=handle,
                        auth_pass=auth_pass,
                        auto_replace=auto_replace,
                        replace_lease_id=replace_lease_id,
                    )
                    replace_lease_id = None
                else:
                    res = renew_task_report(
                        current_lease_id,
                        problem=problem,
                        gap=gap,
                        handle=handle,
                        auth_pass=auth_pass,
                        auto_recover=True,
                        auto_replace=auto_replace,
                    )
                current_lease_id = res["lease_id"]
                consecutive_errors = 0
                ticks += 1
                if emit_stdout:
                    print(json.dumps(res, ensure_ascii=False), flush=True)
                elif res.get("recovered"):
                    print(
                        f"Note: display heartbeat self-healed to lease {current_lease_id} for {gap}.",
                        file=sys.stderr,
                        flush=True,
                    )
            except DeskRefusal as refusal:
                if refusal.status == 401 and consecutive_errors == 0:
                    consecutive_errors += 1
                    print(f"Note: {refusal}; refreshing contributor pass.", file=sys.stderr, flush=True)
                    auth_pass = auth_pass_fn()
                    delay = min(cadence, 5)
                elif refusal.reason == "task_closed" or refusal.status in {400, 403, 404}:
                    print(refusal, file=sys.stderr, flush=True)
                    if worker is not None:
                        return worker.wait()
                    raise
                elif refusal.status == 409 and refusal.reason == "already_reporting" and not auto_replace:
                    print(refusal, file=sys.stderr, flush=True)
                    if worker is not None:
                        return worker.wait()
                    raise
                elif refusal.status == 410:
                    # Drop the dead lease ID so the next tick re-registers instead of
                    # repeatedly sending a retired lease_id to display-renew.
                    current_lease_id = None
                    consecutive_errors += 1
                    delay = min(cadence, 10 * (2 ** min(consecutive_errors - 1, 2)))
                    print(
                        f"Note: {refusal}; resetting lease and retrying heartbeat in {delay}s.",
                        file=sys.stderr,
                        flush=True,
                    )
                elif refusal.status in _RETRYABLE_STATUS:
                    consecutive_errors += 1
                    base_delay = min(cadence, 10 * (2 ** min(consecutive_errors - 1, 2)))
                    retry_after = getattr(refusal, "retry_after", None)
                    delay = max(base_delay, retry_after) if isinstance(retry_after, (int, float)) and retry_after > 0 else base_delay
                    print(
                        f"Note: {refusal}; retrying heartbeat in {delay}s.",
                        file=sys.stderr,
                        flush=True,
                    )
                elif 400 <= refusal.status < 500:
                    # Non-retryable client error (e.g. repeated 401, 409 conflict, 422):
                    # stop instead of looping indefinitely every 15s.
                    print(refusal, file=sys.stderr, flush=True)
                    if worker is not None:
                        return worker.wait()
                    raise
                else:
                    consecutive_errors += 1
                    delay = min(cadence, 15)
                    print(
                        f"Note: {refusal}; retrying heartbeat in {delay}s.",
                        file=sys.stderr,
                        flush=True,
                    )
            except (SystemExit, OSError, ValueError) as error:
                consecutive_errors += 1
                delay = min(cadence, 10 * (2 ** min(consecutive_errors - 1, 2)))
                print(
                    f"Note: {error}; retrying heartbeat in {delay}s.",
                    file=sys.stderr,
                    flush=True,
                )

            if max_ticks is not None and ticks >= max_ticks:
                return worker.wait() if worker is not None else 0
            rc = _wait(delay)
            if rc is not None:
                return rc
    except KeyboardInterrupt:
        if worker is not None and worker.poll() is None:
            worker.terminate()
            try:
                return worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                return worker.wait()
        return 0
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
