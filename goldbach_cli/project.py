"""Commands for opt-in project desks, independent of frozen proof tasks."""
import argparse
import json
import re
from http.client import HTTPException

from .config import SITE, authenticated_login, cli_command
from .http_auth import load_latest_cached_contributor_pass, staging_auth_header
from .v3_control import ApiError, Client


def main(argv):
    parser = argparse.ArgumentParser(prog="goldbach-cli project")
    parser.add_argument("action", choices=["show", "join", "work", "heartbeat", "claim", "submit"])
    parser.add_argument("project")
    parser.add_argument("task", nargs="?")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9-]{1,100}", args.project):
        parser.error("invalid project slug")
    if (args.action in ("claim", "submit")) != (args.task is not None):
        parser.error("claim requires a task ID, submit requires a PR number")
    body = {}
    if args.action == "submit":
        if not re.fullmatch("[1-9][0-9]{0,9}", args.task):
            parser.error("expected a positive PR number")
        body = {"pr": int(args.task)}
    elif args.action == "claim":
        body = {"task": args.task}
    path = "/api/v1/projects/" + args.project
    headers = {}
    if SITE == "https://staging.goldbach.tech" and (auth := staging_auth_header()):
        headers["X-Goldbach-Staging-Auth"] = auth
    if args.action != "show":
        login = authenticated_login()
        credential = load_latest_cached_contributor_pass(handle=login, site=SITE) if login else None
        if not credential:
            raise SystemExit("Sign in with goldbach-cli auth on the current site first.")
    try:
        if args.action == "show":
            result = Client(SITE).request("GET", path, extra_headers=headers)
        else:
            result = Client(SITE, contributor_pass=credential).request(
                "POST", f"{path}/{args.action}", json_body=body,
                extra_headers=headers,
            )
    except ApiError as exc:
        if 400 <= exc.status < 500 and exc.code != "invalid_response":
            raise SystemExit(f"Project request failed ({exc.code})") from None
        reason = exc.code
    except (OSError, HTTPException) as exc:
        reason = type(exc).__name__
    else:
        if result.get("project") == args.project:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        reason = "unexpected project response"

    if args.action == "show":
        raise SystemExit(f"Project request failed ({reason})")
    # A missing reply does not tell us whether the server applied the POST.
    check = cli_command("project", "show", args.project)
    raise SystemExit(
        f"Project {args.action} outcome is unknown ({reason}). Check `{check}` before retrying."
    )
