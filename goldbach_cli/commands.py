"""Subcommand handlers for the Goldbach v3 CLI."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from .core.config import DEFAULT_URL, load_config, record_local_submission, save_config
from .core.lean_guard import collect_submission_files, local_preflight, pack_gbdl_v2
from .core.output import emit_error, print_json
from .core.transport import Client, build_client


class CliExit(SystemExit):
    """Controlled CLI exit with optional already-emitted error."""


def _as_json(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False))


def _resolve_login_token(args: argparse.Namespace) -> str:
    if getattr(args, "token_stdin", False):
        token = sys.stdin.read().strip()
        if not token:
            raise ValueError("No token received on stdin")
        return token
    token = (getattr(args, "token", None) or os.environ.get("GB_TOKEN") or "").strip()
    if not token:
        raise ValueError("Provide --token, --token-stdin, or set GB_TOKEN")
    return token


def cmd_login(args: argparse.Namespace) -> None:
    cfg = load_config()
    url = args.url or os.environ.get("GB_URL") or cfg.get("url") or DEFAULT_URL
    sock = args.unix_socket or ""
    token = _resolve_login_token(args)
    client = Client(url, token=token, unix_socket=sock)
    who = client.request("GET", "/api/v1/whoami")
    cfg.update({"url": url.rstrip("/"), "token": token, "unix_socket": sock, "handle": who["handle"]})
    path = save_config(cfg)
    if _as_json(args):
        print_json({"ok": True, "handle": who["handle"], "scopes": who.get("scopes", []), "config_path": str(path)})
        return
    print(f"Logged in as {who['handle']} (scopes={','.join(who.get('scopes', []))}) -> saved to {path}")


def cmd_whoami(args: argparse.Namespace) -> None:
    client = build_client(args)
    print_json(client.request("GET", "/api/v1/whoami"))


def cmd_tasks(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request(
        "GET",
        "/api/v1/tasks",
        params={
            "desk": args.desk,
            "status": args.status,
            "ready_only": "1" if args.ready else "",
            "q": args.query,
            "limit": args.limit,
            "offset": args.offset,
        },
    )
    if _as_json(args):
        print_json(res)
        return
    print(f"Tasks: {len(res['tasks'])} / {res['total']} (desk={args.desk or 'all'}, status={args.status})")
    for t in res["tasks"]:
        zh = (t.get("plain_statement") or {}).get("zh") or (t.get("plain_statement") or {}).get("en") or ""
        snippet = zh.replace("\n", " ")[:72]
        print(f"  {t['id']:42s} [{t['desk']:10s}] {t['points']:4d}pt  {t['readiness']:15s}  {snippet}")


def cmd_show(args: argparse.Namespace) -> None:
    client = build_client(args)
    print_json(client.request("GET", f"/api/v1/tasks/{args.task_id}"))


def cmd_prepare(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request("POST", "/api/v1/prepare", json_body={"task_id": args.task_id, "kind": args.kind})
    if args.out:
        out_path = Path(args.out)
        if out_path.is_dir():
            out_path = out_path / Path(res["target_file"]).name
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(res["template"], encoding="utf-8")
        if _as_json(args):
            print_json({"ok": True, "out": str(out_path), "target_module": res["target_module"], "target_file": res["target_file"]})
        else:
            print(f"Wrote template to {out_path} (module={res['target_module']})")
    else:
        print_json(res)


def _run_preflight(client: Client, task_id: str, path: str, kind: str) -> tuple[dict[str, Any], dict[str, bytes], list[str]]:
    prep = client.request("POST", "/api/v1/prepare", json_body={"task_id": task_id, "kind": kind})
    pol = client.request("GET", "/api/v1/policy")
    verified = set((client.request("GET", "/verified-imports.json") or {}).keys())
    files = collect_submission_files(Path(path), prep["target_file"])
    errs = local_preflight(
        files,
        entry_file=prep["target_file"],
        kind=kind,
        task_imports=prep["task"].get("imports") or [],
        policy_doc=pol,
        verified_modules=verified,
    )
    return prep, files, errs


def cmd_check(args: argparse.Namespace) -> None:
    client = build_client(args)
    prep, files, errs = _run_preflight(client, args.task_id, args.path, args.kind)
    total_bytes = sum(len(v) for v in files.values())
    if errs:
        if _as_json(args):
            emit_error("Local preflight failed", as_json=True, code="preflight_failed", details=errs)
        else:
            print("PREFLIGHT FAILED:", file=sys.stderr)
            for e in errs:
                print(f"  - {e}", file=sys.stderr)
        raise CliExit(1)

    if _as_json(args):
        print_json(
            {
                "ok": True,
                "file_count": len(files),
                "total_bytes": total_bytes,
                "target_module": prep["target_module"],
                "target_file": prep["target_file"],
            }
        )
    else:
        print(f"PREFLIGHT OK ({len(files)} file(s), {total_bytes} bytes, target={prep['target_module']})")


def _wait_submission(client: Client, sub_id: str, *, poll_interval: float = 2.0, as_json: bool = False) -> dict[str, Any]:
    last_state = None
    while True:
        sub = client.request("GET", f"/api/v1/submissions/{sub_id}")
        stage = (sub.get("job") or {}).get("stage", sub["state"])
        if not as_json and (sub["state"], stage) != last_state:
            print(f"  [{time.strftime('%H:%M:%S')}] {sub_id} state={sub['state']} stage={stage}", flush=True)
            last_state = (sub["state"], stage)
        if sub["state"] in ("accepted", "rejected", "error", "cancelled", "superseded"):
            return sub
        time.sleep(poll_interval)


def cmd_submit(args: argparse.Namespace) -> None:
    client = build_client(args)
    if not args.skip_preflight:
        prep, files, errs = _run_preflight(client, args.task_id, args.path, args.kind)
        if errs:
            if _as_json(args):
                emit_error("Local preflight failed", as_json=True, code="preflight_failed", details=errs)
            else:
                print("LOCAL PREFLIGHT FAILED:", file=sys.stderr)
                for e in errs:
                    print(f"  - {e}", file=sys.stderr)
            raise CliExit(1)
    else:
        prep = client.request("POST", "/api/v1/prepare", json_body={"task_id": args.task_id, "kind": args.kind})
        files = collect_submission_files(Path(args.path), prep["target_file"])

    if len(files) > 1 or sum(len(v) for v in files.values()) > 256 * 1024:
        gz_payload = pack_gbdl_v2(files)
        res = client.request(
            "POST",
            "/api/v1/submissions",
            params={
                "task_id": args.task_id,
                "kind": args.kind,
                "model": args.model,
                "harness": args.harness,
                "harness_version": args.harness_version,
            },
            raw_body=gz_payload,
            content_type="application/gzip",
        )
    else:
        res = client.request(
            "POST",
            "/api/v1/submissions",
            json_body={
                "task_id": args.task_id,
                "kind": args.kind,
                "model": args.model,
                "harness": args.harness,
                "harness_version": args.harness_version,
                "files": [
                    {"path": rel, "content": raw.decode("utf-8")}
                    for rel, raw in sorted(files.items())
                ],
            },
        )

    record_local_submission({"submitted_at": int(time.time()), **res})
    if not args.wait:
        print_json(res)
        return

    as_json = _as_json(args)
    if not as_json:
        print(f"Submitted {res['submission_id']} ({res['file_count']} file(s), {res['total_bytes']} bytes) -> waiting...")
    final = _wait_submission(client, res["submission_id"], poll_interval=args.poll_interval, as_json=as_json)
    if as_json:
        print_json(final)
    else:
        print(f"RESULT: {final['state'].upper()} (points={final['points_awarded']}, elapsed={final['elapsed_ms']}ms)")
        if final.get("diagnostic"):
            print(f"DIAGNOSTIC:\n{final['diagnostic']}")
    if final["state"] != "accepted":
        raise CliExit(2)


def cmd_status(args: argparse.Namespace) -> None:
    client = build_client(args)
    if args.wait:
        sub = _wait_submission(client, args.submission_id, poll_interval=args.poll_interval, as_json=_as_json(args))
    else:
        sub = client.request("GET", f"/api/v1/submissions/{args.submission_id}")
    print_json(sub)


def cmd_cancel(args: argparse.Namespace) -> None:
    client = build_client(args)
    print_json(client.request("POST", f"/api/v1/submissions/{args.submission_id}/cancel"))


def cmd_report(args: argparse.Namespace) -> None:
    client = build_client(args)
    payload: dict[str, Any] = {"task_id": args.task_id}
    if args.replace is not None:
        if args.replace < 1:
            raise ValueError("--replace must be a positive integer lease ID")
        payload["replace_lease_id"] = args.replace
    print_json(client.request("POST", "/api/v1/heartbeats", json_body=payload))


def cmd_renew_report(args: argparse.Namespace) -> None:
    if args.lease_id < 1:
        raise ValueError("lease_id must be a positive integer")
    client = build_client(args)
    print_json(client.request("POST", f"/api/v1/heartbeats/{args.lease_id}/renew", json_body={}))


def cmd_task_add(args: argparse.Namespace) -> None:
    client = build_client(args)
    if args.file:
        payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
        if isinstance(payload, list):
            payload = {"desk": args.desk or "goldbach", "tasks": payload}
        elif args.desk and "desk" not in payload and "problem" not in payload:
            payload["desk"] = args.desk
    else:
        if not (args.desk and args.id and args.statement):
            raise ValueError("Either --file or (--desk, --id, --statement) is required")
        payload = {
            "desk": args.desk,
            "id": args.id,
            "route_id": args.route or "default",
            "statement": args.statement,
            "plain_statement": {"zh": args.zh or "", "en": args.en or ""},
            "brief": {"zh": args.brief_zh or "", "en": args.brief_en or ""},
            "source": args.source or "",
            "program": args.program or "",
            "depends_on": [x.strip() for x in (args.depends_on or "").split(",") if x.strip()],
            "imports": [x.strip() for x in (args.imports or "").split(",") if x.strip()],
        }

    res = client.request(
        "POST",
        "/api/v1/tasks",
        params={
            "skip_lean_check": "1" if args.skip_lean_check else "",
            "dry_run": "1" if args.dry_run else "",
        },
        json_body=payload,
    )
    if args.wait and res.get("status") == "checking" and res.get("job_id"):
        jid = res["job_id"]
        while True:
            job = client.request("GET", f"/api/v1/jobs/{jid}")
            if job["state"] in ("completed", "failed", "cancelled"):
                print_json(job)
                if (job.get("result") or {}).get("verdict") != "accepted":
                    raise CliExit(2)
                return
            time.sleep(1.5)
    print_json(res)


def cmd_task_update(args: argparse.Namespace) -> None:
    client = build_client(args)
    patch: dict[str, Any] = {}
    if args.route is not None:
        patch["route_id"] = args.route
    if args.brief_zh is not None or args.brief_en is not None:
        patch["brief"] = {"zh": args.brief_zh or "", "en": args.brief_en or ""}
    if args.imports is not None:
        patch["imports"] = [x.strip() for x in args.imports.split(",") if x.strip()]
    if args.source is not None:
        patch["source"] = args.source
    print_json(client.request("PATCH", f"/api/v1/tasks/{args.task_id}", json_body=patch))


def cmd_task_close(args: argparse.Namespace) -> None:
    client = build_client(args)
    action = "close" if args.action == "close" else "reopen"
    res = client.request("POST", f"/api/v1/tasks/{args.task_id}/{action}", json_body={"reason": getattr(args, "reason", "")})
    print_json(res)


def cmd_route_add(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request(
        "POST",
        "/api/v1/routes",
        json_body={
            "desk": args.desk,
            "id": args.id,
            "title_zh": args.title_zh,
            "title_en": args.title_en,
            "description_zh": args.desc_zh or "",
            "description_en": args.desc_en or "",
            "feeds": [x.strip() for x in (args.feeds or "").split(",") if x.strip()],
        },
    )
    print_json(res)


def cmd_workers(args: argparse.Namespace) -> None:
    client = build_client(args)
    print_json(client.request("GET", "/api/v1/workers"))


def cmd_rankings(args: argparse.Namespace) -> None:
    client = build_client(args)
    print_json(client.request("GET", "/api/v1/rankings", params={"limit": args.limit}))
