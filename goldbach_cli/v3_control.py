"""Goldbach v3 Control-Plane CLI (/api/v1/*) — zero external dependencies.

Supports zero-PR task publishing & lifecycle management (task add/update/close/reopen/move/visibility/delete),
route management (route add/delete), token auth (login/whoami), and one-step v3 proof/refute submissions.
Invoked either via `python goldbach_cli.py v3 ...` or standalone `python gb_cli.py ...` / `gb ...`.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import http.client
import json
import os
import re
import socket
import struct
import sys
import time
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from . import __version__
from .config import COMPILE_PROFILES, add_telemetry_arguments, submission_telemetry

DEFAULT_URL = "https://www.goldbach.tech"

IMPORT_LINE_RE = re.compile(r"^\s*import\s+([A-Za-z0-9_.]+)\s*$")
THEOREM_DECL_RE = re.compile(r"(?m)^\s*(?:private\s+|protected\s+)?theorem\s+[A-Za-z0-9_'.]+")
ALLOWED_ATTR_RE = re.compile(r"@\[(?:local\s+)?simp\]")
ALLOWED_SET_OPTION_RE = re.compile(
    r"set_option\s+(?:maxRecDepth|maxHeartbeats|synthInstance\.maxSize|synthInstance\.maxHeartbeats)\s+\d+\s+in\b"
)
INVISIBLE_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")


def config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    d = base / "goldbach-v3"
    d.mkdir(parents=True, exist_ok=True)
    return d


def state_dir() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
    d = base / "goldbach-v3"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_config() -> dict[str, Any]:
    p = config_dir() / "config.json"
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_config(cfg: dict[str, Any]) -> Path:
    p = config_dir() / "config.json"
    p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, unix_socket: str, timeout: float = 60.0):
        super().__init__("localhost", timeout=timeout)
        self._unix_socket = unix_socket

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._unix_socket)
        self.sock = sock


class ApiError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        super().__init__(f"HTTP {status} ({code}): {message}")
        self.status = status
        self.code = code
        self.message = message
        self.details = details


class Client:
    def __init__(self, base_url: str, token: str = "", unix_socket: str = "", contributor_pass: str = ""):
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        self.unix_socket = unix_socket.strip()
        self.contributor_pass = contributor_pass.strip()

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        raw_body: bytes | None = None,
        content_type: str | None = None,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> Any:
        if params:
            clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean_params:
                path = f"{path}?{urlencode(clean_params)}"
        headers: dict[str, str] = {
            "User-Agent": f"goldbach-proofs-cli-v3/{__version__}",
            "Accept-Encoding": "gzip",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        elif self.contributor_pass:
            headers["X-Goldbach-Auth"] = self.contributor_pass
        if extra_headers:
            for hk, hv in extra_headers.items():
                if hv is not None and hv != "":
                    headers[hk] = str(hv)
        body: bytes | None = raw_body
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif content_type:
            headers["Content-Type"] = content_type

        cenc = ""
        retry_attempts = 3 if method.upper() == "GET" and not self.unix_socket else 1
        for attempt in range(retry_attempts):
            retry_after_hdr = None
            if self.unix_socket:
                conn = UnixHTTPConnection(self.unix_socket, timeout=timeout)
                try:
                    conn.request(method, path, body=body, headers=headers)
                    resp = conn.getresponse()
                    status = resp.status
                    raw = resp.read()
                    ctype = resp.getheader("Content-Type") or ""
                    cenc = resp.getheader("Content-Encoding") or ""
                finally:
                    conn.close()
            else:
                url = self.base_url + path
                req = Request(url, data=body, headers=headers, method=method)
                host = urlparse(url).hostname or ""
                opener = build_opener(ProxyHandler({})) if host in ("127.0.0.1", "localhost", "::1") else None
                try:
                    ctx = opener.open(req, timeout=timeout) if opener else urlopen(req, timeout=timeout)
                    with ctx as resp:
                        status = resp.status
                        raw = resp.read()
                        ctype = resp.headers.get("Content-Type") or ""
                        cenc = resp.headers.get("Content-Encoding") or ""
                except HTTPError as err:
                    status = err.code
                    retry_after_hdr = err.headers.get("Retry-After") if err.headers else None
                    raw = err.read()
                    ctype = err.headers.get("Content-Type") or ""
                    cenc = err.headers.get("Content-Encoding") or ""
                except URLError as err:
                    raise SystemExit(f"Connection failed ({url}): {err.reason}")
            if attempt + 1 < retry_attempts and status in (429, 502, 503, 504):
                delay = float(min(4, attempt + 1))
                if status == 429 and retry_after_hdr:
                    try:
                        parsed_ra = float(str(retry_after_hdr).strip())
                        if parsed_ra > 0:
                            delay = min(60.0, max(1.0, parsed_ra))
                    except ValueError:
                        pass
                time.sleep(delay)
                continue
            break

        if raw and cenc.strip().lower() == "gzip":
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass

        parsed: Any = None
        if "json" in ctype or raw.startswith((b"{", b"[")):
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception:
                parsed = None
        if status >= 400:
            if isinstance(parsed, dict):
                raise ApiError(
                    status,
                    str(parsed.get("error", "http_error")),
                    str(parsed.get("message") or parsed.get("reason") or raw.decode("utf-8", "replace")),
                    parsed.get("details"),
                )
            raise ApiError(status, "http_error", raw.decode("utf-8", "replace")[:400])
        return parsed if parsed is not None else raw


def build_client(args: argparse.Namespace) -> Client:
    cfg = load_config()
    saved_url = cfg.get("url") or DEFAULT_URL
    url = getattr(args, "url", None) or os.environ.get("GB_URL") or saved_url
    token = getattr(args, "token", None) or os.environ.get("GB_TOKEN") or ""
    if not token and cfg.get("token"):
        if url.rstrip("/") == saved_url.rstrip("/"):
            token = cfg["token"]
        else:
            print(f"Saved token is for {saved_url}; run login for {url} or pass --token.", file=sys.stderr)
    sock = getattr(args, "unix_socket", None) or os.environ.get("GB_UNIX_SOCKET") or cfg.get("unix_socket") or ""
    return Client(url, token=token, unix_socket=sock)


def collect_submission_files(source_path: Path, entry_file: str) -> dict[str, bytes]:
    """Read either a single .lean file or a directory of .lean files into {relpath: bytes}."""
    p = source_path.resolve()
    if not p.exists():
        raise SystemExit(f"Path does not exist: {source_path}")
    if p.is_file():
        return {entry_file: p.read_bytes()}

    entry_name = Path(entry_file).name
    entry_stem = Path(entry_file).stem
    entry_prefix = entry_file[:-len(".lean")] + "/"

    def check_path(f: Path) -> None:
        if f.is_symlink() or not f.resolve().is_relative_to(p):
            raise SystemExit(f"Symlink or path outside source directory: {f}")

    lean_files = []
    for f in sorted(p.rglob("*.lean")):
        check_path(f)
        if f.is_file():
            lean_files.append(f)
    if not lean_files:
        raise SystemExit(f"No .lean files found under {source_path}")

    files: dict[str, bytes] = {}
    root_entry = p / entry_name
    if root_entry.is_file():
        files[entry_file] = root_entry.read_bytes()
        for f in lean_files:
            if f == root_entry:
                continue
            rel = f.relative_to(p).as_posix()
            if rel.startswith(entry_stem + "/"):
                rel = rel[len(entry_stem) + 1 :]
            files[entry_prefix + rel] = f.read_bytes()
    else:
        exact = p / entry_file
        if exact.is_file():
            check_path(exact)
            files[entry_file] = exact.read_bytes()
            helper_dir = exact.with_suffix("")
            if helper_dir.is_dir():
                for f in sorted(helper_dir.rglob("*.lean")):
                    check_path(f)
                    if f.is_file():
                        files[f.relative_to(p).as_posix()] = f.read_bytes()
        else:
            raise SystemExit(
                f"Directory {source_path} must contain {entry_name} (entry file) or {entry_file}"
            )
    return files


def pack_gbdl_v2(files: dict[str, bytes]) -> bytes:
    buf = bytearray(b"GBDL\x02")
    buf.extend(struct.pack("<I", len(files)))
    for relpath in sorted(files.keys()):
        raw = files[relpath]
        pb = relpath.encode("utf-8")
        digest = hashlib.sha256(raw).digest()
        buf.extend(struct.pack("<I", len(pb)))
        buf.extend(pb)
        buf.extend(digest)
        buf.extend(struct.pack("<I", len(raw)))
        buf.extend(raw)
    return gzip.compress(bytes(buf), compresslevel=6)


def local_preflight(
    files: dict[str, bytes],
    *,
    entry_file: str,
    kind: str,
    task_imports: list[str],
    policy_doc: dict[str, Any],
    verified_modules: set[str],
) -> list[str]:
    """Client-side preflight driven dynamically by GET /api/v1/policy."""
    errors: list[str] = []
    max_file = int(policy_doc.get("max_file_bytes", 128 * 1024))
    max_bundle = int(policy_doc.get("max_bundle_bytes", 16 * 1024 * 1024))
    max_files = int(policy_doc.get("max_bundle_files", 128))
    max_subdir_depth = int(policy_doc.get("max_subdir_depth", 3))
    max_closure = int(policy_doc.get("max_outside_closure", 1024))
    prefixes = tuple(
        policy_doc.get("always_allowed_import_prefixes")
        or ("Mathlib", "Main", "Statements", "Lib.", "New.", "ResearchSupport.Defs")
    )
    forb_re = re.compile("|".join(policy_doc.get("forbidden_patterns") or [])) if policy_doc.get("forbidden_patterns") else None
    attr_re = re.compile(policy_doc["allowed_attr_pattern"]) if policy_doc.get("allowed_attr_pattern") else ALLOWED_ATTR_RE
    opt_re = re.compile(policy_doc["allowed_set_option_pattern"]) if policy_doc.get("allowed_set_option_pattern") else ALLOWED_SET_OPTION_RE
    invis_re = re.compile(policy_doc["invisible_char_pattern"]) if policy_doc.get("invisible_char_pattern") else INVISIBLE_CHAR_RE

    if len(files) > max_files:
        errors.append(f"too many files ({len(files)} > {max_files})")
    if kind not in ("prove", "refute") and len(files) > 1:
        errors.append(f"kind={kind} only accepts a single file")
    total = sum(len(v) for v in files.values())
    if total > max_bundle:
        errors.append(f"total size {total} exceeds {max_bundle}")
    max_decompressed = policy_doc.get("max_bundle_decompressed_bytes")
    if max_decompressed is not None and (len(files) > 1 or total > 256 * 1024):
        gbdl_size = 9 + total + sum(40 + len(path.encode("utf-8")) for path in files)
        if gbdl_size > int(max_decompressed):
            errors.append(f"decompressed GBDL size {gbdl_size} exceeds {max_decompressed} bytes")

    entry_prefix = entry_file[:-len(".lean")] + "/" if entry_file.endswith(".lean") else ""
    bundle_mods = {
        ".".join(Path(p).with_suffix("").parts[1:])
        for p in files
        if Path(p).parts[:1] == ("lean",) and p.endswith(".lean")
    }
    task_imp_set = set(task_imports)
    ext_community: set[str] = set()
    local_imports: dict[str, list[str]] = {}

    for relpath, raw in sorted(files.items()):
        if not raw:
            errors.append(f"{relpath}: empty file")
            continue
        if len(raw) > max_file:
            errors.append(
                f"{relpath}: exceeds {max_file} bytes ({max_file // 1024} KiB); "
                f"split into helper modules under {entry_prefix or '<entry>/'}"
            )
        if relpath != entry_file and entry_prefix and relpath.startswith(entry_prefix):
            sub = relpath[len(entry_prefix):]
            if sub.count("/") > max_subdir_depth:
                errors.append(f"{relpath}: helper subdirectory depth exceeds {max_subdir_depth}")
        cur_mod = ".".join(Path(relpath).with_suffix("").parts[1:]) if Path(relpath).parts[:1] == ("lean",) and relpath.endswith(".lean") else ""
        if cur_mod:
            local_imports[cur_mod] = []
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"{relpath}: invalid UTF-8 ({exc})")
            continue
        if invis_re.search(text):
            errors.append(f"{relpath}: contains forbidden control/invisible chars")

        in_header = True
        in_block = False
        for lineno, line in enumerate(text.splitlines(), start=1):
            st = line.strip()
            if in_block:
                if "-/" in st:
                    in_block = False
                continue
            if st.startswith("/-"):
                if "-/" not in st[2:]:
                    in_block = True
                continue
            if not st or st.startswith("--"):
                continue
            m = IMPORT_LINE_RE.match(line)
            if m:
                if not in_header:
                    errors.append(f"{relpath}:{lineno}: import must be in file header")
                else:
                    mod = m.group(1)
                    allowed = (
                        mod in bundle_mods
                        or mod in task_imp_set
                        or mod in verified_modules
                        or mod == "Mathlib"
                        or mod.startswith("Mathlib.")
                        or any((mod.startswith(p) if p.endswith(".") else mod == p) for p in prefixes)
                        or ("ResearchSupport.GRH" in task_imp_set and mod.startswith("ResearchSupport.GRHSource."))
                    )
                    if not allowed:
                        errors.append(f"{relpath}:{lineno}: import {mod!r} is not allowed")
                    if cur_mod and mod in bundle_mods:
                        local_imports[cur_mod].append(mod)
                    if mod.startswith("Conjectures.") and mod not in bundle_mods:
                        ext_community.add(mod)
            else:
                in_header = False

        if forb_re:
            cleaned = opt_re.sub("", attr_re.sub("", text))
            hit = forb_re.search(cleaned)
            if hit:
                errors.append(f"{relpath}: forbidden token {hit.group(0)!r}")
        if relpath == entry_file and not THEOREM_DECL_RE.search(text):
            errors.append(f"{relpath}: missing theorem declaration")

    if len(bundle_mods) > 1 and entry_file in files and Path(entry_file).parts[:1] == ("lean",):
        entry_mod = ".".join(Path(entry_file).with_suffix("").parts[1:])
        reachable: dict[str, list[str]] = {}
        pending = [entry_mod]
        while pending:
            node = pending.pop()
            if node not in reachable:
                reachable[node] = local_imports.get(node, [])
                pending.extend(reachable[node])
        try:
            TopologicalSorter(reachable).prepare()
        except CycleError as exc:
            errors.append(f"import cycle involving {exc.args[1][0]}")
        unreachable = sorted(bundle_mods - reachable.keys())
        if unreachable:
            errors.append(f"unreachable helper modules not imported from {entry_mod}: {unreachable}")

    if len(ext_community) > max_closure:
        errors.append(f"community imports ({len(ext_community)}) exceed cap {max_closure}")
    return errors


def record_local_submission(entry: dict[str, Any]) -> None:
    p = state_dir() / "submissions.jsonl"
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ------------------------------------------------------------------
# Subcommand handlers
# ------------------------------------------------------------------

def cmd_login(args: argparse.Namespace) -> None:
    cfg = load_config()
    url = args.url or cfg.get("url") or DEFAULT_URL
    sock = args.unix_socket or ""
    client = Client(url, token=args.token, unix_socket=sock)
    who = client.request("GET", "/api/v1/whoami")
    cfg.update({"url": url.rstrip("/"), "token": args.token.strip(), "unix_socket": sock, "handle": who["handle"]})
    path = save_config(cfg)
    print(f"Logged in as {who['handle']} (scopes={','.join(who['scopes'])}) -> saved to {path}")


def cmd_whoami(args: argparse.Namespace) -> None:
    client = build_client(args)
    print(json.dumps(client.request("GET", "/api/v1/whoami"), indent=2, ensure_ascii=False))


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
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return
    print(f"Tasks: {len(res['tasks'])} / {res['total']} (desk={args.desk or 'all'}, status={args.status})")
    for t in res["tasks"]:
        zh = (t.get("plain_statement") or {}).get("zh") or (t.get("plain_statement") or {}).get("en") or ""
        snippet = zh.replace("\n", " ")[:72]
        hf = t.get("hard_flag")
        hf_tag = ""
        if isinstance(hf, dict):
            state_lbl = "超难题|待审核" if hf.get("pending_review") else "超难题"
            hf_tag = f"  [{state_lbl}: {hf.get('reason_short', '')} (@{hf.get('flagged_by', '')} · {hf.get('model', '')})]"
        print(f"  {t['id']:42s} [{t['desk']:10s}] {t['points']:4d}pt  {t['readiness']:15s}  {snippet}{hf_tag}")


def cmd_show(args: argparse.Namespace) -> None:
    client = build_client(args)
    t = client.request("GET", f"/api/v1/tasks/{args.task_id}")
    print(json.dumps(t, indent=2, ensure_ascii=False))


def cmd_prepare(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request("POST", "/api/v1/prepare", json_body={"task_id": args.task_id, "kind": args.kind})
    if args.out:
        out_path = Path(args.out)
        if out_path.is_dir():
            out_path = out_path / Path(res["target_file"]).name
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(res["template"], encoding="utf-8")
        print(f"Wrote template to {out_path} (module={res['target_module']})")
    else:
        print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_check(args: argparse.Namespace) -> None:
    client = build_client(args)
    prep = client.request("POST", "/api/v1/prepare", json_body={"task_id": args.task_id, "kind": args.kind})
    pol = client.request("GET", "/api/v1/policy")
    verified = set((client.request("GET", "/verified-imports.json") or {}).keys())
    files = collect_submission_files(Path(args.path), prep["target_file"])
    errs = local_preflight(
        files,
        entry_file=prep["target_file"],
        kind=args.kind,
        task_imports=prep["task"].get("imports") or [],
        policy_doc=pol,
        verified_modules=verified,
    )
    if errs:
        print("PREFLIGHT FAILED:", file=sys.stderr)
        for e in errs:
            print(f"  - {e}", file=sys.stderr)
        raise SystemExit(1)
    print(f"PREFLIGHT OK ({len(files)} file(s), {sum(len(v) for v in files.values())} bytes, target={prep['target_module']})")


def _wait_submission(client: Client, sub_id: str, *, poll_interval: float = 2.0, as_json: bool = False) -> dict[str, Any]:
    last_state = None
    seen_log = ""
    while True:
        sub = client.request("GET", f"/api/v1/submissions/{sub_id}")
        stage = (sub.get("job") or {}).get("stage", sub["state"])
        if not as_json:
            if (sub["state"], stage) != last_state:
                print(f"  [{time.strftime('%H:%M:%S')}] {sub_id} state={sub['state']} stage={stage}", flush=True)
                last_state = (sub["state"], stage)
            cur_log = sub.get("ci_log") or ""
            if cur_log and cur_log != seen_log:
                delta = cur_log[len(seen_log):] if cur_log.startswith(seen_log) else cur_log
                if delta.strip():
                    print(delta.rstrip("\n"), flush=True)
                seen_log = cur_log
        if sub["state"] in ("accepted", "rejected", "error", "cancelled", "superseded"):
            return sub
        time.sleep(poll_interval)


def cmd_submit(args: argparse.Namespace) -> None:
    client = build_client(args)
    prep = client.request("POST", "/api/v1/prepare", json_body={"task_id": args.task_id, "kind": args.kind})
    pol = client.request("GET", "/api/v1/policy")
    verified = set((client.request("GET", "/verified-imports.json") or {}).keys())
    files = collect_submission_files(Path(args.path), prep["target_file"])

    if not args.skip_preflight:
        errs = local_preflight(
            files,
            entry_file=prep["target_file"],
            kind=args.kind,
            task_imports=prep["task"].get("imports") or [],
            policy_doc=pol,
            verified_modules=verified,
        )
        if errs:
            print("LOCAL PREFLIGHT FAILED:", file=sys.stderr)
            for e in errs:
                print(f"  - {e}", file=sys.stderr)
            raise SystemExit(1)

    compile_profile = getattr(args, "compile_profile", "auto") or "auto"
    telemetry = submission_telemetry(args)
    if len(files) > 1 or sum(len(v) for v in files.values()) > 256 * 1024:
        if telemetry:
            raise SystemExit("v3 submit telemetry requires JSON (one file up to 256 KiB); omit telemetry flags to submit as gzip.")
        gz_payload = pack_gbdl_v2(files)
        params = {
            "task_id": args.task_id,
            "kind": args.kind,
            "model": args.model,
            "harness": args.harness,
            "harness_version": args.harness_version,
        }
        if compile_profile != "auto":
            params["compile_profile"] = compile_profile
        res = client.request(
            "POST",
            "/api/v1/submissions",
            params=params,
            raw_body=gz_payload,
            content_type="application/gzip",
        )
    else:
        json_body = {
            "task_id": args.task_id,
            "kind": args.kind,
            "model": args.model,
            "harness": args.harness,
            "harness_version": args.harness_version,
            **telemetry,
            "files": [
                {"path": rel, "content": raw.decode("utf-8")}
                for rel, raw in sorted(files.items())
            ],
        }
        if compile_profile != "auto":
            json_body["compile_profile"] = compile_profile
        res = client.request(
            "POST",
            "/api/v1/submissions",
            json_body=json_body,
        )

    record_local_submission({"submitted_at": int(time.time()), **res})
    if not args.wait:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    if not args.json:
        print(f"Submitted {res['submission_id']} ({res['file_count']} file(s), {res['total_bytes']} bytes) -> waiting...")
    final = _wait_submission(client, res["submission_id"], poll_interval=args.poll_interval, as_json=args.json)
    if args.json:
        print(json.dumps(final, indent=2, ensure_ascii=False))
    else:
        print(f"RESULT: {final['state'].upper()} (points={final['points_awarded']}, elapsed={final['elapsed_ms']}ms)")
        if final.get("diagnostic"):
            print(f"DIAGNOSTIC:\n{final['diagnostic']}")
    if final["state"] != "accepted":
        raise SystemExit(2)


def cmd_status(args: argparse.Namespace) -> None:
    client = build_client(args)
    if args.wait:
        sub = _wait_submission(client, args.submission_id, poll_interval=args.poll_interval, as_json=args.json)
    else:
        sub = client.request("GET", f"/api/v1/submissions/{args.submission_id}")
    print(json.dumps(sub, indent=2, ensure_ascii=False))


def cmd_cancel(args: argparse.Namespace) -> None:
    client = build_client(args)
    print(json.dumps(client.request("POST", f"/api/v1/submissions/{args.submission_id}/cancel"), indent=2))


def cmd_task_add(args: argparse.Namespace) -> None:
    client = build_client(args)
    if args.file:
        payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
        if isinstance(payload, list):
            payload = {"desk": args.desk or "goldbach", "tasks": payload}
        elif args.desk and "desk" not in payload and "problem" not in payload:
            payload["desk"] = args.desk
        if args.points_base is not None:
            if isinstance(payload.get("tasks"), list):
                for item in payload["tasks"]:
                    if isinstance(item, dict) and "points_base" not in item:
                        item["points_base"] = args.points_base
            elif "points_base" not in payload:
                payload["points_base"] = args.points_base
    else:
        if not (args.desk and args.id and args.statement):
            raise SystemExit("Either --file or (--desk, --id, --statement) is required")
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
            **({"role": args.role} if getattr(args, "role", None) else {}),
            **({"points_base": args.points_base} if args.points_base is not None else {}),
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
                print(json.dumps(job, indent=2, ensure_ascii=False))
                if (job.get("result") or {}).get("verdict") != "accepted":
                    raise SystemExit(2)
                return
            time.sleep(1.5)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_task_update(args: argparse.Namespace) -> None:
    client = build_client(args)
    patch: dict[str, Any] = {}
    if args.route is not None:
        patch["route_id"] = args.route
    if args.brief_zh is not None or args.brief_en is not None:
        patch["brief"] = {"zh": args.brief_zh or "", "en": args.brief_en or ""}
    if args.imports is not None:
        patch["imports"] = [x.strip() for x in args.imports.split(",") if x.strip()]
    if args.depends_on is not None:
        patch["depends_on"] = [x.strip() for x in args.depends_on.split(",") if x.strip()]
    if args.role is not None:
        patch["role"] = args.role
    if args.source is not None:
        patch["source"] = args.source
    if args.points_base is not None:
        patch["points_base"] = args.points_base
    print(json.dumps(client.request("PATCH", f"/api/v1/tasks/{args.task_id}", json_body=patch), indent=2, ensure_ascii=False))


def cmd_task_close(args: argparse.Namespace) -> None:
    client = build_client(args)
    action = "close" if args.action == "close" else "reopen"
    res = client.request("POST", f"/api/v1/tasks/{args.task_id}/{action}", json_body={"reason": getattr(args, "reason", "")})
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_task_move(args: argparse.Namespace) -> None:
    client = build_client(args)
    body: dict[str, Any] = {"reason": args.reason or ""}
    if args.desk:
        body["desk"] = args.desk
    if args.route is not None:
        body["route_id"] = args.route
    if args.program is not None:
        body["program"] = args.program
    if args.visibility is not None:
        body["visibility"] = args.visibility
    if args.depends_on is not None:
        body["depends_on"] = [x.strip() for x in args.depends_on.split(",") if x.strip()]
    if args.points_base is not None:
        body["points_base"] = args.points_base
    res = client.request("POST", f"/api/v1/tasks/{args.task_id}/move", json_body=body)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_task_visibility(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request(
        "POST",
        f"/api/v1/tasks/{args.task_id}/visibility",
        json_body={"visibility": args.visibility, "reason": args.reason or ""},
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_task_delete(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request(
        "POST",
        f"/api/v1/tasks/{args.task_id}/delete",
        json_body={"reason": args.reason or ""},
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


def _parse_pipe_material(raw: str) -> dict[str, str]:
    parts = [p.strip() for p in raw.split("|", 2)]
    if len(parts) != 3 or not all(parts):
        raise SystemExit(f"Invalid --material {raw!r}; expected 'ZH|EN|URL'")
    return {"zh": parts[0], "en": parts[1], "url": parts[2]}


def _parse_pipe_route(raw: str) -> dict[str, Any]:
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) < 3 or not all(parts[:3]):
        raise SystemExit(f"Invalid --route {raw!r}; expected 'ID|TITLE_ZH|TITLE_EN[|DESC_ZH|DESC_EN]'")
    return {
        "id": parts[0],
        "title_zh": parts[1],
        "title_en": parts[2],
        "description_zh": parts[3] if len(parts) > 3 else "",
        "description_en": parts[4] if len(parts) > 4 else "",
        "feeds": [x.strip() for x in parts[5].split(",") if x.strip()] if len(parts) > 5 else [],
    }


def cmd_desk_list(args: argparse.Namespace) -> None:
    client = build_client(args)
    params: dict[str, Any] = {}
    if args.visibility:
        params["visibility"] = args.visibility
    if args.include_hidden:
        params["include_hidden"] = "1"
    res = client.request("GET", "/api/v1/desks", params=params)
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return
    desks = res.get("desks") or []
    print(f"Total: {len(desks)} desks")
    for d in desks:
        vis = d.get("visibility", "public")
        origin = d.get("origin", "seed")
        print(
            f"  {d['slug']:24s}  [{vis:7s}][{origin:7s}]  "
            f"open={d.get('open_tasks') or 0} proved={d.get('proved_tasks') or 0}  "
            f"{d.get('title_zh') or d.get('title_en') or ''}"
        )


def cmd_desk_show(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request("GET", f"/api/v1/desks/{args.slug}")
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_desk_create(args: argparse.Namespace) -> None:
    from .desks import launch_desk_bundle

    client = build_client(args)
    spec: dict[str, Any] = {}
    if args.file:
        spec = json.loads(Path(args.file).read_text(encoding="utf-8"))
        if not isinstance(spec, dict):
            raise SystemExit("--file must contain a JSON object")
    for arg_name, key in (
        ("slug", "slug"),
        ("title_zh", "title_zh"),
        ("title_en", "title_en"),
        ("question_zh", "question_zh"),
        ("question_en", "question_en"),
        ("summary_zh", "summary_zh"),
        ("summary_en", "summary_en"),
        ("formula", "formula"),
        ("background_zh", "background_zh"),
        ("background_en", "background_en"),
        ("visibility", "visibility"),
    ):
        val = getattr(args, arg_name, None)
        if val is not None and val != "":
            spec[key] = val
    if args.material:
        spec["materials"] = [*list(spec.get("materials") or []), *(_parse_pipe_material(m) for m in args.material)]
    if args.route:
        spec["routes"] = [*list(spec.get("routes") or []), *(_parse_pipe_route(r) for r in args.route)]
    if args.tasks_file:
        raw_tasks = json.loads(Path(args.tasks_file).read_text(encoding="utf-8"))
        task_items = raw_tasks.get("tasks") if isinstance(raw_tasks, dict) else raw_tasks
        if not isinstance(task_items, list):
            raise SystemExit("--tasks-file must contain a JSON list or {tasks: [...]}")
        spec["tasks"] = [*list(spec.get("tasks") or []), *task_items]

    res = launch_desk_bundle(
        client,
        spec,
        dry_run=bool(args.dry_run),
        skip_lean_check=bool(args.skip_lean_check),
        wait_tasks=bool(args.wait),
        verify_live=bool(args.verify),
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if not res.get("ok"):
        raise SystemExit(1)


def cmd_desk_update(args: argparse.Namespace) -> None:
    client = build_client(args)
    patch: dict[str, Any] = {}
    for arg_name, key in (
        ("title_zh", "title_zh"),
        ("title_en", "title_en"),
        ("question_zh", "question_zh"),
        ("question_en", "question_en"),
        ("summary_zh", "summary_zh"),
        ("summary_en", "summary_en"),
        ("formula", "formula"),
        ("background_zh", "background_zh"),
        ("background_en", "background_en"),
        ("visibility", "visibility"),
        ("reason", "reason"),
    ):
        val = getattr(args, arg_name, None)
        if val is not None:
            patch[key] = val
    if args.materials_file:
        patch["materials"] = json.loads(Path(args.materials_file).read_text(encoding="utf-8"))
    elif args.material:
        patch["materials"] = [_parse_pipe_material(m) for m in args.material]
    if not patch:
        raise SystemExit("Provide at least one field to update")
    res = client.request("PATCH", f"/api/v1/desks/{args.slug}", json_body=patch)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_desk_visibility(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request(
        "POST",
        f"/api/v1/desks/{args.slug}/visibility",
        json_body={"visibility": args.visibility, "reason": args.reason or ""},
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_desk_verify(args: argparse.Namespace) -> None:
    from .desks import verify_desk_live

    client = build_client(args)
    res = verify_desk_live(client, args.slug)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if not res.get("ok"):
        raise SystemExit(1)


def cmd_mcp(args: argparse.Namespace) -> None:
    from .mcp_server import GoldbachMcpServer, build_mcp_client

    client = build_mcp_client(args)
    GoldbachMcpServer(client).serve_stdio()


def cmd_task_rate(args: argparse.Namespace) -> None:
    from .mcp_server import (
        build_mcp_client,
        validate_rating_feedback_local,
        validate_rating_stars_local,
    )

    try:
        stars = validate_rating_stars_local(args.stars)
        feedback = validate_rating_feedback_local(args.feedback or "")
    except ValueError as exc:
        raise SystemExit(f"Invalid rating arguments: {exc}") from None
    client = build_mcp_client(args)
    res = client.request(
        "POST",
        f"/api/v1/tasks/{quote(args.task_id, safe='')}/rating",
        json_body={
            "stars": stars,
            "feedback": feedback,
            "rater_type": args.rater_type,
            "source_channel": "cli",
            "model": (args.model or "").strip(),
            "harness": (args.harness or "").strip(),
            "client_name": "goldbach-v3-cli",
            "client_version": str(__version__),
        },
        extra_headers={
            "X-Goldbach-Channel": "cli",
            "X-Goldbach-Client-Name": "goldbach-v3-cli",
            "X-Goldbach-Client-Version": str(__version__),
        },
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_ratings_board(args: argparse.Namespace) -> None:
    from .mcp_server import build_mcp_client

    client = build_mcp_client(args)
    res = client.request(
        "GET",
        "/api/v1/task-ratings/board",
        params={
            "desk": args.desk or "",
            "label": args.label or "all",
            "status": args.status or "all",
            "q": args.query or "",
            "sort": args.sort or "order",
            "limit": args.limit,
            "offset": args.offset,
        },
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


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
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_route_delete(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request(
        "POST",
        f"/api/v1/routes/{args.desk}/{args.id}/delete",
        json_body={"reason": args.reason or ""},
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_workers(args: argparse.Namespace) -> None:
    client = build_client(args)
    print(json.dumps(client.request("GET", "/api/v1/workers"), indent=2, ensure_ascii=False))


def cmd_rankings(args: argparse.Namespace) -> None:
    client = build_client(args)
    print(json.dumps(client.request("GET", "/api/v1/rankings", params={"limit": args.limit}), indent=2, ensure_ascii=False))


def cmd_hard_flag_add(args: argparse.Namespace) -> None:
    reason = " ".join(str(args.reason or "").split())
    if not 4 <= len(reason) <= 15:
        raise SystemExit(f"Invalid --reason: must be 4..15 Unicode characters (got {len(reason)})")
    client = build_client(args)
    res = client.request(
        "POST",
        f"/api/v1/tasks/{args.task_id}/hard-flag",
        json_body={
            "reason_short": reason,
            "model": args.model,
            "evidence": args.evidence or "",
            "harness": args.harness or "",
            "source_channel": "cli",
        },
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_hard_flag_list(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request(
        "GET",
        "/api/v1/hard-flags",
        params={
            "status": args.status,
            "desk": args.desk or None,
            "task_id": args.task_id or None,
            "flagger_handle": args.handle or None,
            "limit": args.limit,
            "offset": args.offset,
        },
    )
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return
    flags = res.get("flags") or []
    print(f"Hard flags: {len(flags)} / {res.get('total', len(flags))} (status={args.status})")
    for f in flags:
        print(
            f"  #{f['flag_id']:<4d} [{f['status']:17s}] {f['task_id']:36s} "
            f"@{f['flagged_by']} ({f['model']})  {f['reason_short']}"
        )


def cmd_hard_flag_show(args: argparse.Namespace) -> None:
    client = build_client(args)
    print(json.dumps(client.request("GET", f"/api/v1/hard-flags/{args.flag_id}"), indent=2, ensure_ascii=False))


def cmd_hard_flag_review(args: argparse.Namespace) -> None:
    client = build_client(args)
    note = str(args.note or "").strip()
    if args.decision == "reject" and len(" ".join(note.split())) < 4:
        raise SystemExit("--note of at least 4 characters is required when --decision reject")
    res = client.request(
        "POST",
        f"/api/v1/hard-flags/{args.flag_id}/review",
        json_body={"decision": args.decision, "review_note": note},
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_hard_flag_my_permission(args: argparse.Namespace) -> None:
    client = build_client(args)
    print(json.dumps(client.request("GET", "/api/v1/hard-flags/my-permission"), indent=2, ensure_ascii=False))


def cmd_hard_flag_permissions(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request(
        "GET",
        "/api/v1/admin/hard-flag-permissions",
        params={"include_restored": "1" if args.include_restored else "", "limit": args.limit},
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_hard_flag_restore(args: argparse.Namespace) -> None:
    client = build_client(args)
    res = client.request(
        "POST",
        f"/api/v1/admin/hard-flag-permissions/{args.target}/restore",
        json_body={"note": args.note or ""},
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


def build_parser(*, prog: str = "gb") -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog, description="Goldbach v3 Control-Plane (/api/v1/*) publishing & admin CLI")
    p.add_argument("--url", help=f"Server URL (default: {DEFAULT_URL} or GB_URL)")
    p.add_argument("--token", help="Bearer API token (or GB_TOKEN)")
    p.add_argument("--unix-socket", help="Direct Unix domain socket path on server host")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_login = sub.add_parser("login", help="Save server URL and bearer token locally")
    p_login.add_argument("--token", required=True)
    p_login.set_defaults(func=cmd_login)

    p_who = sub.add_parser("whoami", help="Verify current token & scopes")
    p_who.set_defaults(func=cmd_whoami)

    p_tasks = sub.add_parser("tasks", help="List tasks")
    p_tasks.add_argument("--desk", default="")
    p_tasks.add_argument("--status", default="open", choices=["open", "proved", "refuted", "closed", "all"])
    p_tasks.add_argument("--ready", action="store_true")
    p_tasks.add_argument("-q", "--query", default="")
    p_tasks.add_argument("--limit", type=int, default=30)
    p_tasks.add_argument("--offset", type=int, default=0)
    p_tasks.add_argument("--json", action="store_true")
    p_tasks.set_defaults(func=cmd_tasks)

    p_show = sub.add_parser("show", help="Show full detail for a task")
    p_show.add_argument("task_id")
    p_show.set_defaults(func=cmd_show)

    p_prep = sub.add_parser("prepare", help="Get target module/file and starter template")
    p_prep.add_argument("task_id")
    p_prep.add_argument("--kind", default="prove", choices=["prove", "refute", "cut"])
    p_prep.add_argument("--out", help="Write starter .lean file to path or directory")
    p_prep.set_defaults(func=cmd_prepare)

    p_chk = sub.add_parser("check", help="Run local static preflight against server policy")
    p_chk.add_argument("task_id")
    p_chk.add_argument("path", help="Single .lean file or proof directory")
    p_chk.add_argument("--kind", default="prove", choices=["prove", "refute", "cut"])
    p_chk.set_defaults(func=cmd_check)

    p_sub = sub.add_parser("submit", help="One-step submit a .lean file or proof directory")
    p_sub.add_argument("task_id")
    p_sub.add_argument("path", help="Single .lean file or proof directory")
    p_sub.add_argument("--kind", default="prove", choices=["prove", "refute", "cut"])
    p_sub.add_argument("--model", default="unknown")
    p_sub.add_argument("--harness", default="custom-agent")
    p_sub.add_argument("--harness-version", default="")
    add_telemetry_arguments(p_sub)
    p_sub.add_argument("--compile-profile", default="auto", choices=COMPILE_PROFILES)
    p_sub.add_argument("--skip-preflight", action="store_true")
    p_sub.add_argument("--wait", action="store_true", help="Wait until verification finishes")
    p_sub.add_argument("--poll-interval", type=float, default=2.0)
    p_sub.add_argument("--json", action="store_true")
    p_sub.set_defaults(func=cmd_submit)

    p_st = sub.add_parser("status", help="Inspect submission status")
    p_st.add_argument("submission_id")
    p_st.add_argument("--wait", action="store_true")
    p_st.add_argument("--poll-interval", type=float, default=2.0)
    p_st.add_argument("--json", action="store_true")
    p_st.set_defaults(func=cmd_status)

    p_can = sub.add_parser("cancel", help="Cancel a queued submission")
    p_can.add_argument("submission_id")
    p_can.set_defaults(func=cmd_cancel)

    p_task = sub.add_parser("task", help="Publish, update, move, or close tasks (zero-PR)")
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
    p_tadd.add_argument("--role", choices=("lemma", "target", "conditional", "endpoint"))
    p_tadd.add_argument(
        "--points-base",
        type=int,
        help="Initial points base (default 1; publish up to 500, admin up to 100000; +1 per 3 min)",
    )
    p_tadd.add_argument("--skip-lean-check", action="store_true")
    p_tadd.add_argument("--dry-run", action="store_true")
    p_tadd.add_argument("--wait", action="store_true")
    p_tadd.set_defaults(func=cmd_task_add)

    p_tupd = tsub.add_parser("update", help="Update non-frozen metadata of a task")
    p_tupd.add_argument("task_id")
    p_tupd.add_argument("--route")
    p_tupd.add_argument("--brief-zh")
    p_tupd.add_argument("--brief-en")
    p_tupd.add_argument("--imports")
    p_tupd.add_argument("--depends-on")
    p_tupd.add_argument("--role", choices=("lemma", "target", "conditional", "endpoint"))
    p_tupd.add_argument("--source")
    p_tupd.add_argument("--points-base", type=int, help="Update initial points base on an open task (admin, 1..100000)")
    p_tupd.set_defaults(func=cmd_task_update)

    p_tcls = tsub.add_parser("close", help="Close an open task")
    p_tcls.add_argument("task_id")
    p_tcls.add_argument("--reason", required=True)
    p_tcls.set_defaults(func=cmd_task_close, action="close")

    p_trop = tsub.add_parser("reopen", help="Reopen a closed task")
    p_trop.add_argument("task_id")
    p_trop.set_defaults(func=cmd_task_close, action="reopen")

    p_tmov = tsub.add_parser("move", help="Move a task to another desk/route (admin)")
    p_tmov.add_argument("task_id")
    p_tmov.add_argument("--desk", default="")
    p_tmov.add_argument("--route")
    p_tmov.add_argument("--program")
    p_tmov.add_argument("--visibility", choices=("public", "hidden", "archived"))
    p_tmov.add_argument("--depends-on")
    p_tmov.add_argument("--points-base", type=int)
    p_tmov.add_argument("--reason", default="")
    p_tmov.set_defaults(func=cmd_task_move)

    p_tvis = tsub.add_parser("visibility", help="Update task visibility (admin)")
    p_tvis.add_argument("task_id")
    p_tvis.add_argument("--visibility", required=True, choices=("public", "hidden", "archived"))
    p_tvis.add_argument("--reason", default="")
    p_tvis.set_defaults(func=cmd_task_visibility)

    p_tdel = tsub.add_parser("delete", help="Delete a task (publish/admin)")
    p_tdel.add_argument("task_id")
    p_tdel.add_argument("--reason", default="")
    p_tdel.set_defaults(func=cmd_task_delete)

    p_trate = tsub.add_parser("rate", help="Rate a task 1..5 stars with optional <=100-char private feedback")
    p_trate.add_argument("task_id")
    p_trate.add_argument("--stars", required=True, type=int, choices=(1, 2, 3, 4, 5))
    p_trate.add_argument("--feedback", default="", help="Optional private feedback (<=100 chars, admin-only)")
    p_trate.add_argument("--model", default="", help="AI model identifier (e.g. claude-opus-4-6)")
    p_trate.add_argument("--harness", default="", help="Optional agent harness name")
    p_trate.add_argument("--rater-type", choices=("ai", "human"), default="ai")
    p_trate.set_defaults(func=cmd_task_rate)

    p_rboard = sub.add_parser("ratings", help="Browse the public task rating board")
    p_rboard.add_argument("--desk", default="")
    p_rboard.add_argument(
        "--label",
        default="all",
        choices=("all", "none", "well_reviewed", "overwhelmingly_positive", "mixed", "overwhelmingly_negative"),
    )
    p_rboard.add_argument("--status", default="all", choices=("all", "open", "proved", "refuted", "closed"))
    p_rboard.add_argument("--query", "-q", default="")
    p_rboard.add_argument("--sort", default="order", choices=("order", "rating_desc", "rating_asc", "count_desc", "recent"))
    p_rboard.add_argument("--limit", type=int, default=24)
    p_rboard.add_argument("--offset", type=int, default=0)
    p_rboard.set_defaults(func=cmd_ratings_board)

    p_desk = sub.add_parser("desk", help="Launch, inspect, update, and verify research desks (publish/admin)")
    dsub = p_desk.add_subparsers(dest="dcmd", required=True)

    p_dlist = dsub.add_parser("list", help="List research desks")
    p_dlist.add_argument("--visibility", choices=("public", "reserve", "all", "deleted"))
    p_dlist.add_argument("--include-hidden", action="store_true")
    p_dlist.add_argument("--json", action="store_true")
    p_dlist.set_defaults(func=cmd_desk_list)

    p_dshow = dsub.add_parser("show", help="Show full profile and routes for a desk")
    p_dshow.add_argument("slug")
    p_dshow.set_defaults(func=cmd_desk_show)

    p_dadd = dsub.add_parser("create", aliases=["launch"], help="Launch a new research desk (reuses publish token)")
    p_dadd.add_argument("--file", help="JSON desk specification file")
    p_dadd.add_argument("--slug", default="")
    p_dadd.add_argument("--title-zh", default="")
    p_dadd.add_argument("--title-en", default="")
    p_dadd.add_argument("--question-zh", default="")
    p_dadd.add_argument("--question-en", default="")
    p_dadd.add_argument("--summary-zh", default="")
    p_dadd.add_argument("--summary-en", default="")
    p_dadd.add_argument("--formula", default="")
    p_dadd.add_argument("--background-zh", default="")
    p_dadd.add_argument("--background-en", default="")
    p_dadd.add_argument("--material", action="append", help="Repeatable 'ZH|EN|URL' reference material")
    p_dadd.add_argument("--route", action="append", help="Repeatable 'ID|TITLE_ZH|TITLE_EN[|DESC_ZH|DESC_EN[|FEEDS]]'")
    p_dadd.add_argument("--tasks-file", help="Optional JSON file of initial tasks to publish onto the new desk")
    p_dadd.add_argument("--visibility", choices=("public", "reserve"))
    p_dadd.add_argument("--skip-lean-check", action="store_true")
    p_dadd.add_argument("--dry-run", action="store_true")
    p_dadd.add_argument("--wait", action="store_true", help="Wait for initial task Lean check jobs to finish")
    p_dadd.add_argument("--verify", action="store_true", help="Verify live HTML/API endpoints after public launch")
    p_dadd.set_defaults(func=cmd_desk_create)

    p_dupd = dsub.add_parser("update", help="Update metadata or visibility of a desk")
    p_dupd.add_argument("slug")
    p_dupd.add_argument("--title-zh")
    p_dupd.add_argument("--title-en")
    p_dupd.add_argument("--question-zh")
    p_dupd.add_argument("--question-en")
    p_dupd.add_argument("--summary-zh")
    p_dupd.add_argument("--summary-en")
    p_dupd.add_argument("--formula")
    p_dupd.add_argument("--background-zh")
    p_dupd.add_argument("--background-en")
    p_dupd.add_argument("--material", action="append", help="Replace materials with repeatable 'ZH|EN|URL'")
    p_dupd.add_argument("--materials-file", help="JSON file containing materials list")
    p_dupd.add_argument("--visibility", choices=("public", "reserve", "deleted"))
    p_dupd.add_argument("--reason")
    p_dupd.set_defaults(func=cmd_desk_update)

    p_dvis = dsub.add_parser("visibility", help="Switch desk visibility (public/reserve; deleted requires admin)")
    p_dvis.add_argument("slug")
    p_dvis.add_argument("--visibility", required=True, choices=("public", "reserve", "deleted"))
    p_dvis.add_argument("--reason", default="")
    p_dvis.set_defaults(func=cmd_desk_visibility)

    p_dver = dsub.add_parser("verify", help="Verify a launched desk's API and live public pages")
    p_dver.add_argument("slug")
    p_dver.set_defaults(func=cmd_desk_verify)

    p_mcp = sub.add_parser("mcp", help="Run local stdio MCP server for AI-driven desk launch & task publishing")
    p_mcp.set_defaults(func=cmd_mcp)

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
    p_radd.set_defaults(func=cmd_route_add)

    p_rdel = rsub.add_parser("delete", help="Delete a route (admin)")
    p_rdel.add_argument("--desk", required=True)
    p_rdel.add_argument("--id", required=True)
    p_rdel.add_argument("--reason", default="")
    p_rdel.set_defaults(func=cmd_route_delete)

    p_w = sub.add_parser("workers", help="List registered workers")
    p_w.set_defaults(func=cmd_workers)

    p_r = sub.add_parser("rankings", help="Show leaderboard")
    p_r.add_argument("--limit", type=int, default=30)
    p_r.set_defaults(func=cmd_rankings)

    p_hf = sub.add_parser("hard-flag", help="Flag ultra-hard tasks and review hard-flag queue (publish/admin)")
    hfsub = p_hf.add_subparsers(dest="hfcmd", required=True)

    p_hf_add = hfsub.add_parser("add", help="Flag an open task as ultra-hard (4..15 char reason)")
    p_hf_add.add_argument("task_id")
    p_hf_add.add_argument("--reason", required=True, help="4..15 Unicode character explanation")
    p_hf_add.add_argument("--model", required=True, help="Model ID used (or 'human')")
    p_hf_add.add_argument("--evidence", default="", help="Optional extended note for reviewers (<=500 chars)")
    p_hf_add.add_argument("--harness", default="", help="Optional agent harness name")
    p_hf_add.set_defaults(func=cmd_hard_flag_add)

    p_hf_list = hfsub.add_parser("list", help="List ultra-hard problem flags")
    p_hf_list.add_argument(
        "--status",
        default="pending_review",
        choices=["pending_review", "approved", "rejected", "superseded_solved", "revoked", "active", "all"],
    )
    p_hf_list.add_argument("--desk", default="")
    p_hf_list.add_argument("--task-id", default="")
    p_hf_list.add_argument("--handle", default="")
    p_hf_list.add_argument("--limit", type=int, default=50)
    p_hf_list.add_argument("--offset", type=int, default=0)
    p_hf_list.add_argument("--json", action="store_true")
    p_hf_list.set_defaults(func=cmd_hard_flag_list)

    p_hf_show = hfsub.add_parser("show", help="Show full reviewer detail for one hard flag (publish/admin)")
    p_hf_show.add_argument("flag_id", type=int)
    p_hf_show.set_defaults(func=cmd_hard_flag_show)

    p_hf_rev = hfsub.add_parser("review", help="Approve (+15 pts) or reject (revoke permission) a pending hard flag")
    p_hf_rev.add_argument("flag_id", type=int)
    p_hf_rev.add_argument("--decision", required=True, choices=["approve", "reject"])
    p_hf_rev.add_argument("--note", default="", help="Review note (required >=4 chars when rejecting)")
    p_hf_rev.set_defaults(func=cmd_hard_flag_review)

    p_hf_me = hfsub.add_parser("my-permission", help="Check your own hard-flag permission & pending quota")
    p_hf_me.set_defaults(func=cmd_hard_flag_my_permission)

    p_hf_perms = hfsub.add_parser("permissions", help="List revoked hard-flag permissions (admin)")
    p_hf_perms.add_argument("--include-restored", action="store_true")
    p_hf_perms.add_argument("--limit", type=int, default=100)
    p_hf_perms.set_defaults(func=cmd_hard_flag_permissions)

    p_hf_res = hfsub.add_parser("restore", help="Manually restore a revoked user's hard-flag permission (admin)")
    p_hf_res.add_argument("target", help="Contributor handle or identity_key")
    p_hf_res.add_argument("--note", default="")
    p_hf_res.set_defaults(func=cmd_hard_flag_restore)

    return p


def main(argv: list[str] | None = None, *, prog: str = "gb") -> None:
    parser = build_parser(prog=prog)
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except ApiError as exc:
        print(str(exc), file=sys.stderr)
        if exc.details:
            print(json.dumps(exc.details, indent=2, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
