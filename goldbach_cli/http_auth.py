"""CLI 禁重定向 HTTP 客户端、GitHub 设备认证与本地租约持久化。

【设计意图】
把所有网络请求、防重定向安全策略、贡献者 90 天通行证缓存与本地租约记录集中管理，使业务流程模块（认领/提交/找回）不必关心底层 HTTP 细节与鉴权刷新。

【核心实现】
- `NoRedirect` 与 `DeskRefusal`：禁止静默跨站重定向并结构化传递研究台拒绝原因。
- `desk()`、`load_public_json()`、`manifest_digest()`：研究台 RPC 调用与公开目录哈希计算。
- `authorize_contributor_device()`、`ensure_contributor_pass()`、`load/save_cached_contributor_pass()`、`record/forget_user_lease()`、`release_quietly()`。
"""

import base64
import gzip
import hashlib
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

from .config import (
    DEFAULT_SITE,
    LEASE_TOKEN,
    SITE,
    _RETRYABLE_STATUS,
    cli_command,
    save,
    user_auth_store_path,
    user_lease_store_path,
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class DeskRefusal(SystemExit):
    def __init__(self, action, status, reason, *, hint="", details=None, retry_after=None):
        self.status = status
        self.reason = reason
        self.details = details or {}
        self.retry_after = retry_after
        suffix = f" ({hint})" if hint else ""
        super().__init__(f"Desk {action} failed ({status}): {reason}{suffix}")


def _parse_retry_after(headers, default: float) -> float:
    raw = None
    if headers is not None:
        raw = headers.get("Retry-After")
    if raw is not None:
        try:
            val = float(str(raw).strip())
            if val > 0:
                return min(60.0, max(1.0, val))
        except ValueError:
            pass
    return default


def staging_auth_header():
    raw = os.environ.get("GOLDBACH_STAGING_AUTH", "").strip()
    if not raw:
        return None
    if raw.startswith("Basic "):
        return raw
    return "Basic " + base64.b64encode(raw.encode("utf-8")).decode("ascii")


def _format_ban_hint(body):
    parts = []
    if body.get("permanent"):
        parts.append("permanent")
    elif isinstance(body.get("expires_at"), (int, float)) and body["expires_at"] > 0:
        parts.append("until " + time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(body["expires_at"])))
    reason = str(body.get("reason") or body.get("message") or "").strip()
    if reason:
        parts.append(reason)
    return "; ".join(parts)


def _task_closed_hint(body):
    # Only translate known codes. Keep arbitrary server fields in DeskRefusal.details.
    detail = body.get("task_closed_detail")
    if isinstance(detail, str):
        hint = {
            "closed": "the task lifecycle is closed",
            "statement_drift": "the listed statement does not match the open record",
            "missing_opening": "the task has no opening record",
            "no_binding": "the task has no active lifecycle binding",
        }.get(detail)
        if hint:
            return hint
    status = body.get("gap_status")
    if isinstance(status, str):
        return {
            "claims_closed": "claims are closed",
            "cut_inactive": "the generated task is no longer active",
            "proved": "the task is already proved",
            "refuted": "the task has been refuted",
            "reward_window_closed": "the reward window has closed",
            "statement_changed": "the task statement changed",
        }.get(status, "")
    return ""


def _read_decoded(response, limit=None):
    raw = response.read() if limit is None else response.read(limit)
    if raw and (getattr(response, "headers", None) or {}).get("Content-Encoding", "").strip().lower() == "gzip":
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
    return raw


def _read_error_json(error, limit=8192):
    """Consume and close refused requests, also reporting when the body exceeds limit."""
    with error:
        try:
            raw = error.read(limit + 1)
            if len(raw) > limit:
                return None, True
            if raw and (getattr(error, "headers", None) or {}).get("Content-Encoding", "").strip().lower() == "gzip":
                try:
                    raw = gzip.decompress(raw)
                except OSError:
                    pass
            value = json.loads(raw)
        except (ValueError, EOFError, OSError, http.client.HTTPException, zlib.error, RecursionError):
            return None, False
        return (value if isinstance(value, dict) else None), False


def _error_json(error, limit=8192):
    """Consume and close refused requests even on proxy pages and broken gzip."""
    body, _ = _read_error_json(error, limit)
    return body


def _desk_response(action, response):
    """Parse a successful Desk RPC without echoing an unexpected response body."""
    try:
        raw = _read_decoded(response)
    except http.client.IncompleteRead:
        received = "an incomplete response"
    except (EOFError, zlib.error):
        received = "an unreadable gzip response"
    else:
        try:
            result = json.loads(raw)
        except (ValueError, RecursionError):
            headers = getattr(response, "headers", None) or {}
            media_type = headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if not raw.strip():
                received = "an empty response"
            elif media_type == "text/html" or raw.lstrip()[:16].lower().startswith((b"<!doctype html", b"<html")):
                received = "HTML"
            else:
                received = "invalid JSON"
        else:
            if isinstance(result, dict):
                return result
            received = "a non-object JSON value"

    # A 2xx reply with an unreadable body does not establish refusal of a write.
    status = getattr(response, "status", None)
    status_text = f" (HTTP {status})" if status is not None else ""
    message = (
        f"Desk {action} returned {received}{status_text}. Expected a JSON object. "
        "Check GOLDBACH_SITE (https://www.goldbach.tech for the public service), "
        "your proxy, and possible site maintenance."
    )
    if action in {"submit", "submit-direct", "upload"}:
        message += " Check submission status before trying again."
    raise SystemExit(message)


def desk(action, data, token=None, *, problem="goldbach", auth_pass=None):
    prefix = "" if problem == "goldbach" else "/problems/" + problem
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
    }
    staging_auth = staging_auth_header()
    if staging_auth:
        headers["X-Goldbach-Staging-Auth"] = staging_auth
    if token:
        headers["Authorization"] = "Bearer " + token
    if auth_pass:
        headers["X-Goldbach-Auth"] = auth_pass
    if action in {"claim", "recover", "submit"} and os.environ.get("GOLDBACH_FLEET_FILE"):
        headers["X-Goldbach-Fleet"] = Path(os.environ["GOLDBACH_FLEET_FILE"]).read_text(encoding="ascii").strip()
    payload = json.dumps(data).encode()
    if action == "claim" and isinstance(data.get("token"), str):
        attempts = 2
    elif action in {"recover", "auth-device-start", "display-register", "display-renew", "display-switch"}:
        attempts = 3
    else:
        attempts = 1
    retry_codes = _RETRYABLE_STATUS if action.startswith("display-") else {502, 503, 504}
    for attempt in range(attempts):
        request = urllib.request.Request(
            f"{SITE}{prefix}/api/desk/{action}", data=payload, headers=headers
        )
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
                return _desk_response(action, response)
        except urllib.error.HTTPError as error:
            retry_after = _parse_retry_after(error.headers, min(4.0, float(attempt + 1))) if error.code == 429 else None
            if attempt + 1 < attempts and error.code in retry_codes:
                error.close()
                delay = retry_after if retry_after is not None else min(4, attempt + 1)
                if error.code == 429 or delay >= 2.0:
                    print(
                        f"Desk {action} returned HTTP {error.code}; waiting {delay:g}s before retry "
                        f"({attempt + 1}/{attempts - 1})...",
                        file=sys.stderr,
                    )
                time.sleep(delay)
                continue
            body = _error_json(error) or {}
            message = body.get("error")
            if not isinstance(message, str):
                message = "request refused"
            hint = ""
            if message == "already_reporting":
                hint = f"reporting {body.get('gap')} on {body.get('desk')}; use report GAP --replace {body.get('lease_id')} to switch"
            elif message in {"account_banned", "actor_banned"} and isinstance(body, dict):
                hint = _format_ban_hint(body)
            if isinstance(body, dict) and isinstance(body.get("reasons"), dict) and body["reasons"]:
                items = [(str(k), str(v)) for k, v in body["reasons"].items()]
                hint = "; ".join(f"{k}: {v}" for k, v in items[:5])
                if len(items) > 5:
                    hint += f"; +{len(items) - 5} more"
            elif not hint and isinstance(body, dict):
                detail_msg = str(body.get("reason") or body.get("message") or "").strip()
                if detail_msg and detail_msg != str(message):
                    hint = detail_msg
                elif error.code == 409 and message == "task_closed":
                    hint = _task_closed_hint(body)
            for secret in (token, data.get("token"), auth_pass, staging_auth):
                if isinstance(secret, str) and secret:
                    message = message.replace(secret, "[hidden]")
                    hint = hint.replace(secret, "[hidden]")
            raise DeskRefusal(
                action,
                error.code,
                message,
                hint=hint,
                details=body if isinstance(body, dict) else {},
                retry_after=retry_after,
            ) from None
        except (urllib.error.URLError, TimeoutError) as error:
            if attempt + 1 < attempts:
                time.sleep(1)
                continue
            reason = getattr(error, "reason", error)
            raise SystemExit(f"Could not reach the Goldbach desk: {reason}") from None


def post_control_plane_hard_flag(task_id, payload, *, auth_pass=None, bearer_token=None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
    }
    staging_auth = staging_auth_header()
    if staging_auth:
        headers["X-Goldbach-Staging-Auth"] = staging_auth
    if bearer_token:
        headers["Authorization"] = "Bearer " + bearer_token.strip()
    elif auth_pass:
        headers["X-Goldbach-Auth"] = auth_pass
    req = urllib.request.Request(
        f"{SITE}/api/v1/tasks/{urllib.parse.quote(str(task_id), safe='')}/hard-flag",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as response:
            return _desk_response("flag-hard", response)
    except urllib.error.HTTPError as error:
        body = _error_json(error) or {}
        code = str(body.get("error") or "request refused")
        msg = str(body.get("message") or "")
        for secret in (auth_pass, bearer_token, staging_auth):
            if secret:
                code, msg = code.replace(secret, "[hidden]"), msg.replace(secret, "[hidden]")
        raise DeskRefusal("flag-hard", error.code, code, hint=msg, details=body if isinstance(body, dict) else {}) from None
    except (urllib.error.URLError, TimeoutError) as error:
        reason = getattr(error, "reason", error)
        raise SystemExit(f"Could not reach Goldbach server: {reason}") from None


def load_public_json(opener, url, *, attempts=3):
    headers = {"Accept": "application/json", "Accept-Encoding": "gzip"}
    staging_auth = staging_auth_header()
    if staging_auth and isinstance(url, str) and url.startswith(SITE + "/"):
        headers["X-Goldbach-Staging-Auth"] = staging_auth
    for attempt in range(max(1, int(attempts))):
        request = urllib.request.Request(url, headers=headers)
        try:
            with opener.open(request, timeout=30) as response:
                content = response.read()
                if (getattr(response, "headers", None) or {}).get("Content-Encoding", "").strip().lower() == "gzip":
                    content = gzip.decompress(content)
            return json.loads(content)
        except urllib.error.HTTPError as error:
            if attempt + 1 < attempts and error.code in {429, 502, 503, 504}:
                delay = _parse_retry_after(error.headers, float(2 ** attempt)) if error.code == 429 else float(min(4, attempt + 1))
                error.close()
                if error.code == 429 or delay >= 2.0:
                    print(
                        f"Server returned HTTP {error.code}; waiting {delay:g}s before retry "
                        f"({attempt + 1}/{attempts - 1})...",
                        file=sys.stderr,
                    )
                time.sleep(delay)
                continue
            error.close()
            raise


def manifest_digest(manifest):
    return hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode()).hexdigest()


LEGACY_SITES = frozenset({DEFAULT_SITE, "https://www.movan.tech/goldbach"})


def _cache_key(handle, site):
    # Retain the original key for the primary site for older CLI versions.
    return handle.lower() if site == DEFAULT_SITE else f"{handle.lower()}@{site}"


def _find_pass(*, handle="", site=None, min_lifetime=60):
    site = (site or SITE).rstrip("/")
    try:
        entries = json.loads(user_auth_store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(entries, dict):
        return ""
    cutoff = int(time.time()) + min_lifetime
    best_updated, best_pass = -1, ""
    for key, item in entries.items():
        if not isinstance(item, dict):
            continue
        if "site" in item:
            if item["site"] != site:
                continue
        elif site not in LEGACY_SITES:
            continue
        if handle and key not in (handle.lower(), _cache_key(handle, site)):
            continue
        token = item.get("contributor_pass")
        updated = item.get("updated_at", 0)
        if (isinstance(token, str) and token and type(item.get("expires_at")) is int
                and item["expires_at"] > cutoff and type(updated) is int and updated >= best_updated):
            best_updated, best_pass = updated, token
    return best_pass


def load_cached_contributor_pass(handle):
    if not handle:
        return None
    return _find_pass(handle=handle, min_lifetime=3600) or None


def load_latest_cached_contributor_pass(handle="", *, site=None):
    # Never fall back from a named account to another user's most recent pass.
    return _find_pass(handle=handle, site=site)


def save_cached_contributor_pass(handle, contributor_pass, github_uid, expires_at):
    store = user_auth_store_path()
    store.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        entries = json.loads(store.read_text(encoding="utf-8")) if store.is_file() else {}
        if not isinstance(entries, dict):
            entries = {}
    except (OSError, ValueError):
        entries = {}
    entries[_cache_key(handle, SITE)] = {
        "site": SITE,
        "contributor_pass": contributor_pass,
        "github_uid": github_uid,
        "expires_at": expires_at,
        "updated_at": int(time.time()),
    }
    save(store, entries)
    try:
        os.chmod(store, 0o600)
    except OSError:
        pass


def authorize_contributor_device(problem, handle):
    device_url = "https://github.com/login/device"
    grant = desk("auth-device-start", {"handle": handle}, problem=problem)
    code, ticket = grant.get("user_code"), grant.get("ticket")
    expires = grant.get("expires_at")
    if (grant.get("state") != "authorization_pending" or grant.get("verification_uri") != device_url
            or not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", code)
            or not isinstance(ticket, str) or not LEASE_TOKEN.fullmatch(ticket)
            or type(expires) is not int or not 0 < expires - int(time.time()) <= 1800):
        raise SystemExit("The Goldbach desk returned an invalid GitHub authorization request.")
    print(f"Open {device_url}, enter {code}, and approve Goldbach as @{handle}.", file=sys.stderr, flush=True)
    transient_errors = 0
    delay = grant.get("retry_after")
    while True:
        if type(delay) is not int or not 1 <= delay <= 1800:
            raise SystemExit("The Goldbach desk returned an invalid authorization interval.")
        if time.time() + delay >= expires:
            raise SystemExit(f"GitHub authorization expired. Run `{cli_command()} auth` to retry.")
        time.sleep(delay)
        try:
            grant = desk("auth-device-poll", {"ticket": ticket}, problem=problem)
        except DeskRefusal as refusal:
            if refusal.status in _RETRYABLE_STATUS and transient_errors < 6:
                transient_errors += 1
                print(
                    f"Note: {refusal}; retrying authorization poll in {delay}s ({transient_errors}/6).",
                    file=sys.stderr, flush=True,
                )
                continue
            raise
        except SystemExit as failure:
            if transient_errors < 6:
                transient_errors += 1
                print(
                    f"Note: {failure}; retrying authorization poll in {delay}s ({transient_errors}/6).",
                    file=sys.stderr, flush=True,
                )
                continue
            raise
        transient_errors = 0
        if grant.get("state") == "authorization_pending":
            delay = grant.get("retry_after")
            continue
        authorized_handle = grant.get("handle")
        if (not isinstance(authorized_handle, str) or authorized_handle.casefold() != handle.casefold()
                or not isinstance(grant.get("contributor_pass"), str)
                or not grant["contributor_pass"] or type(grant.get("github_uid")) is not int
                or grant["github_uid"] <= 0 or type(grant.get("expires_at")) is not int
                or grant["expires_at"] <= int(time.time())):
            raise SystemExit("GitHub authorization did not match the current GitHub CLI account.")
        return grant


def ensure_contributor_pass(problem, handle, *, gist=None, challenge_token=None, expires_at=None, refresh=False):
    cached = None if refresh else load_cached_contributor_pass(handle)
    if cached and gist is None:
        return cached
    if gist is not None:
        if not challenge_token or expires_at is None or expires_at < 1:
            raise SystemExit("Provide --challenge <TOKEN> and --expires <UNIX_TIMESTAMP> alongside --gist.")
        verified = desk("auth-verify", {
            "handle": handle,
            "gist": gist,
            "challenge": challenge_token,
            "expires_at": expires_at,
        }, problem=problem)
    else:
        verified = authorize_contributor_device(problem, handle)
    save_cached_contributor_pass(
        handle, verified["contributor_pass"], verified["github_uid"], verified["expires_at"]
    )
    return verified["contributor_pass"]


def record_user_lease(token, *, handle, problem, gap=None, kind="prove"):
    if not isinstance(token, str) or not LEASE_TOKEN.fullmatch(token):
        return
    try:
        store = user_lease_store_path()
        store.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        entries = json.loads(store.read_text(encoding="utf-8")) if store.is_file() else []
        if not isinstance(entries, list):
            entries = []
        entries = [item for item in entries if isinstance(item, dict) and item.get("token") != token]
        entries.append({
            "token": token,
            "site": SITE,
            "handle": handle.lower(),
            "problem": problem,
            "gap": gap,
            "kind": kind,
            "updated_at": int(time.time()),
        })
        save(store, entries[-256:])
    except (OSError, ValueError):
        pass


def forget_user_lease(token):
    try:
        store = user_lease_store_path()
        if not store.is_file():
            return
        entries = json.loads(store.read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            return
        filtered = [item for item in entries if isinstance(item, dict) and item.get("token") != token]
        if len(filtered) != len(entries):
            save(store, filtered)
    except (OSError, ValueError):
        pass


def release_quietly(token, *, problem="goldbach", reason="abandoned"):
    try:
        desk("release", {"reason": reason}, token, problem=problem)
        forget_user_lease(token)
        return True
    except DeskRefusal as refusal:
        if refusal.reason in {"invalid_lease", "lease_released", "lease_expired", "lease_completed"}:
            forget_user_lease(token)
            return False
        raise
