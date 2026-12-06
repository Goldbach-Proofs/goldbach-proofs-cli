"""Argument parser and main entrypoint for the Goldbach v3 CLI."""

from __future__ import annotations

import argparse
from . import __version__, commands
from .core.config import DEFAULT_URL
from .core.lean_guard import PreflightInputError
from .core.output import emit_error, ensure_utf8_stdio
from .core.transport import ApiError


def _add_json_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit structured JSON output")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="goldbach_cli.py", description="Goldbach v3 zero-dependency submission & task CLI")
    p.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--url", help=f"Server URL (default: {DEFAULT_URL} or GB_URL)")
    p.add_argument("--token", help="Bearer API token (or GB_TOKEN)")
    p.add_argument("--unix-socket", help="Direct Unix domain socket path on server host")
    p.add_argument("--json", action="store_true", default=False, help="Emit structured JSON output")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_login = sub.add_parser("login", help="Save server URL and bearer token locally")
    p_login.add_argument("--token", help="Bearer API token (or set GB_TOKEN)")
    p_login.add_argument("--token-stdin", action="store_true", help="Read bearer token from stdin")
    _add_json_flag(p_login)
    p_login.set_defaults(func=commands.cmd_login)

    p_who = sub.add_parser("whoami", help="Verify current token & scopes")
    _add_json_flag(p_who)
    p_who.set_defaults(func=commands.cmd_whoami)

    p_tasks = sub.add_parser("tasks", help="List tasks")
    p_tasks.add_argument("--desk", default="")
    p_tasks.add_argument("--status", default="open", choices=["open", "proved", "refuted", "closed", "all"])
    p_tasks.add_argument("--ready", action="store_true")
    p_tasks.add_argument("-q", "--query", default="")
    p_tasks.add_argument("--limit", type=int, default=30)
    p_tasks.add_argument("--offset", type=int, default=0)
    _add_json_flag(p_tasks)
    p_tasks.set_defaults(func=commands.cmd_tasks)

    p_show = sub.add_parser("show", help="Show full detail for a task")
    p_show.add_argument("task_id")
    _add_json_flag(p_show)
    p_show.set_defaults(func=commands.cmd_show)

    p_prep = sub.add_parser("prepare", help="Get target module/file and starter template")
    p_prep.add_argument("task_id")
    p_prep.add_argument("--kind", default="prove", choices=["prove", "refute", "cut"])
    p_prep.add_argument("--out", help="Write starter .lean file to path or directory")
    _add_json_flag(p_prep)
    p_prep.set_defaults(func=commands.cmd_prepare)

    p_chk = sub.add_parser("check", help="Run local static preflight against server policy")
    p_chk.add_argument("task_id")
    p_chk.add_argument("path", help="Single .lean file or proof directory")
    p_chk.add_argument("--kind", default="prove", choices=["prove", "refute", "cut"])
    _add_json_flag(p_chk)
    p_chk.set_defaults(func=commands.cmd_check)

    p_sub = sub.add_parser("submit", help="One-step submit a .lean file or proof directory")
    p_sub.add_argument("task_id")
    p_sub.add_argument("path", help="Single .lean file or proof directory")
    p_sub.add_argument("--kind", default="prove", choices=["prove", "refute", "cut"])
    p_sub.add_argument("--model", default="unknown")
    p_sub.add_argument("--harness", default="custom-agent")
    p_sub.add_argument("--harness-version", default="")
    p_sub.add_argument("--skip-preflight", action="store_true")
    p_sub.add_argument("--wait", action="store_true", help="Wait until verification finishes")
    p_sub.add_argument("--poll-interval", type=float, default=2.0)
    _add_json_flag(p_sub)
    p_sub.set_defaults(func=commands.cmd_submit)

    p_st = sub.add_parser("status", help="Inspect submission status")
    p_st.add_argument("submission_id")
    p_st.add_argument("--wait", action="store_true")
    p_st.add_argument("--poll-interval", type=float, default=2.0)
    _add_json_flag(p_st)
    p_st.set_defaults(func=commands.cmd_status)

    p_can = sub.add_parser("cancel", help="Cancel a queued submission")
    p_can.add_argument("submission_id")
    _add_json_flag(p_can)
    p_can.set_defaults(func=commands.cmd_cancel)

    p_rep = sub.add_parser("report", help="Report active work on a task (+1 pt/hr heartbeat bonus)")
    p_rep.add_argument("task_id")
    p_rep.add_argument("--replace", type=int, default=None, help="Replace an active heartbeat lease ID when switching tasks")
    _add_json_flag(p_rep)
    p_rep.set_defaults(func=commands.cmd_report)

    p_ren = sub.add_parser("renew-report", help="Renew an active task heartbeat lease every 60s")
    p_ren.add_argument("lease_id", type=int)
    _add_json_flag(p_ren)
    p_ren.set_defaults(func=commands.cmd_renew_report)

    p_task = sub.add_parser("task", help="Publish, update, or close tasks (zero-PR)")
    tsub = p_task.add_subparsers(dest="tcmd", required=True)

    p_tadd = tsub.add_parser("add", help="Publish one or more tasks")
    p_tadd.add_argument("--file", help="JSON file containing single task or {desk, tasks:[...]}")
    p_tadd.add_argument("--desk", default="")
    p_tadd.add_argument("--route", default="default")
    p_tadd.add_argument("--id", default="")
    p_tadd.add_argument("--statement", default="")
    p_tadd.add_argument("--zh", default="")
    p_tadd.add_argument("--en", default="")
    p_tadd.add_argument("--brief-zh", default="")
    p_tadd.add_argument("--brief-en", default="")
    p_tadd.add_argument("--source", default="")
    p_tadd.add_argument("--program", default="")
    p_tadd.add_argument("--depends-on", default="")
    p_tadd.add_argument("--imports", default="")
    p_tadd.add_argument("--skip-lean-check", action="store_true")
    p_tadd.add_argument("--dry-run", action="store_true")
    p_tadd.add_argument("--wait", action="store_true")
    _add_json_flag(p_tadd)
    p_tadd.set_defaults(func=commands.cmd_task_add)

    p_tupd = tsub.add_parser("update", help="Update non-frozen metadata of a task")
    p_tupd.add_argument("task_id")
    p_tupd.add_argument("--route")
    p_tupd.add_argument("--brief-zh")
    p_tupd.add_argument("--brief-en")
    p_tupd.add_argument("--imports")
    p_tupd.add_argument("--source")
    _add_json_flag(p_tupd)
    p_tupd.set_defaults(func=commands.cmd_task_update)

    p_tcls = tsub.add_parser("close", help="Close an open task")
    p_tcls.add_argument("task_id")
    p_tcls.add_argument("--reason", required=True)
    _add_json_flag(p_tcls)
    p_tcls.set_defaults(func=commands.cmd_task_close, action="close")

    p_trop = tsub.add_parser("reopen", help="Reopen a closed task")
    p_trop.add_argument("task_id")
    _add_json_flag(p_trop)
    p_trop.set_defaults(func=commands.cmd_task_close, action="reopen")

    p_rt = sub.add_parser("route", help="Manage routes")
    rsub = p_rt.add_subparsers(dest="rcmd", required=True)
    p_radd = rsub.add_parser("add", help="Create or update a route")
    p_radd.add_argument("--desk", required=True)
    p_radd.add_argument("--id", required=True)
    p_radd.add_argument("--title-zh", required=True)
    p_radd.add_argument("--title-en", required=True)
    p_radd.add_argument("--desc-zh", default="")
    p_radd.add_argument("--desc-en", default="")
    p_radd.add_argument("--feeds", default="")
    _add_json_flag(p_radd)
    p_radd.set_defaults(func=commands.cmd_route_add)

    p_w = sub.add_parser("workers", help="List registered Pull workers")
    _add_json_flag(p_w)
    p_w.set_defaults(func=commands.cmd_workers)

    p_r = sub.add_parser("rankings", help="Show leaderboard")
    p_r.add_argument("--limit", type=int, default=30)
    _add_json_flag(p_r)
    p_r.set_defaults(func=commands.cmd_rankings)

    return p


def main(argv: list[str] | None = None) -> None:
    ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    try:
        args.func(args)
    except commands.CliExit:
        raise
    except ApiError as exc:
        emit_error(str(exc), as_json=as_json, code=exc.code, details=exc.details)
        raise SystemExit(1) from exc
    except (PreflightInputError, ConnectionError, ValueError) as exc:
        emit_error(str(exc), as_json=as_json, code="cli_error")
        raise SystemExit(1) from exc
