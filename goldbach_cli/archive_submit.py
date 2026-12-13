"""Minimal local submitter for Goldbach multi-file proof archives (.tar.gz / .zip) and folders.

Supports:
  1. Legacy Desk folder submission (default): prepare-task -> submit-direct -> GBDL v2 PUT
     (credits the main website leaderboard + merges into main).
  2. v3 Control-Plane one-step submission (--v3-token): POST /api/v1/submissions with tar.gz/GBDL.
  3. Local preflight + live task check (--dry-run) and status polling (--status).
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import re
import secrets
import struct
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

from .config import SITE, authenticated_login, infer_problem_for_gap, submission_telemetry
from .http_auth import DeskRefusal, NoRedirect, desk, ensure_contributor_pass
from .lean_guard import MOD_SPACING_HINT, MOD_SPACING_RE

MAX_FILE_BYTES = 128 * 1024
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
MAX_BUNDLE_FILES = 128
MAX_SUBDIR_DEPTH = 3

ENTRY_PATH_RE = re.compile(r"^lean/Conjectures/[A-Z][A-Za-z0-9]*/[A-Z][A-Za-z0-9]*\.lean$")
BUNDLE_PATH_RE = re.compile(r"^lean/Conjectures/[A-Z][A-Za-z0-9]*/[A-Z][A-Za-z0-9]*(?:/[A-Z][A-Za-z0-9]*)*\.lean$")
IMPORT_LINE_RE = re.compile(r"^import ([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*)[ \t]*$")
AFTER_IMPORT_RE = re.compile(r"(^|[^A-Za-z0-9_])import([^A-Za-z0-9_]|$)")
THM_DECL_RE = re.compile(r"^\s*(@\[(local )?simp\] )?((private|protected) )?theorem ")
LIMIT_OPT_RE = re.compile(
    r"set_option (maxRecDepth|maxHeartbeats|synthInstance\.maxSize|synthInstance\.maxHeartbeats) ([0-9]+) in(?![A-Za-z0-9_])"
)
# Empirically calibrated across all 29,106 accepted .lean files in main (0.00% false positives).
SET_OPTION_BOUNDS: dict[str, tuple[int, int]] = {
    "maxHeartbeats": (0, 1_000_000_000),
    "maxRecDepth": (1, 2_000_000),
    "synthInstance.maxHeartbeats": (1, 500_000),
    "synthInstance.maxSize": (1, 2_048),
}
MAX_HEARTBEATS_OPTION_OCCURRENCES_PER_FILE = 1_000
TACTIC_BOMB_RE = re.compile(
    r"\b(?:interval_cases|fin_cases)\b[^\n;]*(?:\n[^\n;]*){0,3}?<;>\s*try\s*\(?\s*decide(?!\s*\+\s*kernel)\b"
)
SIMP_ATTR_RE = re.compile(r"@\[(local )?simp\]")


_LEAN_COMMENT_OUTSIDE_RE = re.compile(r"--|/-")
_LEAN_COMMENT_INSIDE_RE = re.compile(r"/-|-/")


def _strip_lean_comments(text: str) -> str:
    """Strip Lean `--` line comments and nested `/- ... -/` block comments while preserving newlines."""
    if "--" not in text and "/-" not in text:
        return text
    out: list[str] = []
    pos = 0
    depth = 0
    n = len(text)
    while pos < n:
        if depth == 0:
            m = _LEAN_COMMENT_OUTSIDE_RE.search(text, pos)
            if not m:
                out.append(text[pos:])
                break
            out.append(text[pos : m.start()])
            if m.group(0) == "--":
                nl = text.find("\n", m.end())
                if nl == -1:
                    break
                pos = nl
            else:
                depth = 1
                pos = m.end()
        else:
            m = _LEAN_COMMENT_INSIDE_RE.search(text, pos)
            if not m:
                out.append("\n" * text.count("\n", pos))
                break
            out.append("\n" * text.count("\n", pos, m.start()))
            if m.group(0) == "/-":
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    out.append(" ")
            pos = m.end()
    return "".join(out)
INVISIBLE_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

_B, _A = r"(?<![A-Za-z0-9_])", r"(?![A-Za-z0-9_])"
FORBIDDEN_RE = re.compile("".join([
    r'"|[«»]|simproc|builtin_|native|bv_decide|ofReduce|reduceNat|reduceBool',
    "|" + _B + r"(Lean|System|IO|Elab|Meta|Lake|FS|Process|EIO)" + _A,
    r"|_root_" + _A + r"|RealWorld|BaseIO|include_str|notation|[A-Za-z0-9_]%|polyrith|initialize|run_cmd|run_tac|run_elab|run_meta|by_elab",
    "|" + _B + r"elab|" + _B + r"macro|" + _B + "syntax" + _A + "|" + _B + "attribute" + _A,
    "|" + _B + "axiom" + _A + "|" + _B + "opaque" + _A + r"|unsafe|" + _B + "partial" + _A + r"|sorry|" + _B + "admit" + _A,
    r"|#[a-z_][a-z_]{2,}|implemented_by|extern",
    r"|`\([a-z]+\||\$\(|%\[|@\[|register_|declare_|lcProof|lcUnreachable|" + _B + "infix|" + _B + "prefix" + _A + "|" + _B + "postfix" + _A,
    r"|set_option|binder_predicate|unif_hint|^\s*add_\w+|unseal|compile_inductive|irreducible_def",
]))


def _http_json(
    method: str,
    url: str,
    *,
    body: Any = None,
    headers: dict[str, str] | None = None,
    timeout: int = 30,
) -> tuple[int, Any]:
    hdrs = {"Accept": "application/json", **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read(8192).decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw)
        except ValueError:
            detail = raw
        raise SystemExit(f"HTTP {err.code} from {method} {url}: {detail}") from None


def read_proof_source(path: Path) -> dict[str, bytes]:
    """Read a .tar.gz / .tgz / .zip archive or a directory into sorted {relpath: bytes}."""
    if not path.exists():
        raise SystemExit(f"Source path does not exist: {path}")
    files: dict[str, bytes] = {}
    if path.is_dir():
        root = path.resolve()
        for item in sorted(path.rglob("*.lean")):
            if item.is_symlink() or not item.resolve().is_relative_to(root):
                raise SystemExit(f"Symlink or path outside source directory: {item}")
            if item.is_file():
                rel = item.relative_to(path).as_posix()
                files[rel] = item.read_bytes()
        if not files:
            raise SystemExit(f"No .lean files found under directory: {path}")
        return dict(sorted(files.items()))

    name = path.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = info.filename.replace("\\", "/").lstrip("./")
                files[rel] = zf.read(info.filename)
    elif name.endswith((".tar.gz", ".tgz")):
        with tarfile.open(path, "r:gz") as tf:
            for m in tf:
                if m.isdir():
                    continue
                if not m.isfile() or m.issym() or m.islnk():
                    raise SystemExit(f"Unsupported non-regular tar entry: {m.name!r}")
                rel = m.name.replace("\\", "/")
                while rel.startswith("./"):
                    rel = rel[2:]
                f = tf.extractfile(m)
                assert f is not None
                files[rel] = f.read()
    else:
        raise SystemExit("Source must be a directory or .tar.gz / .tgz / .zip archive")
    return dict(sorted(files.items()))


def detect_entry(files: dict[str, bytes], explicit_entry: str | None = None) -> str:
    """Detect or validate the entry .lean file inside the proof bundle."""
    if explicit_entry:
        if explicit_entry not in files:
            raise SystemExit(f"Explicit entry file not found in archive: {explicit_entry}")
        return explicit_entry
    candidates = [p for p in files if ENTRY_PATH_RE.fullmatch(p)]
    if len(candidates) != 1:
        raise SystemExit(f"Could not uniquely infer entry file (candidates={candidates}); pass --entry-file")
    return candidates[0]


def infer_gap_id(module: str, problem: str) -> str | None:
    """Infer content-addressed cut gap ID from Conjectures.Cuts.Task<24hex>."""
    m = re.fullmatch(r"Conjectures\.Cuts\.Task([0-9a-f]{24})", module)
    if m:
        return f"L-{problem}-cut-{m.group(1)}"
    return None


def validate_bundle(
    files: dict[str, bytes],
    entry: str,
    expected_statement: str | None = None,
    *,
    max_file_bytes: int = MAX_FILE_BYTES,
    max_bundle_files: int = MAX_BUNDLE_FILES,
    max_bundle_bytes: int = MAX_BUNDLE_BYTES,
    max_subdir_depth: int = MAX_SUBDIR_DEPTH,
) -> tuple[list[dict[str, Any]], str]:
    """Validate bundle structure, static Lean guards, statement match, and import DAG."""
    errors: list[str] = []
    if not 1 <= len(files) <= max_bundle_files:
        errors.append(f"file count {len(files)} outside 1..{max_bundle_files}")
    prefix = entry[:-5] + "/"
    total = 0
    manifest: list[dict[str, Any]] = []
    mod_of = lambda p: p.removeprefix("lean/").removesuffix(".lean").replace("/", ".")
    entry_mod = mod_of(entry)
    sub_mods = {mod_of(p): p for p in files}
    imports_map: dict[str, list[str]] = {}

    for rel in sorted(files):
        raw = files[rel]
        if not BUNDLE_PATH_RE.fullmatch(rel) or (rel != entry and not rel.startswith(prefix)):
            errors.append(f"disallowed path: {rel}")
        elif rel != entry and rel[len(prefix):].count("/") > max_subdir_depth:
            errors.append(f"{rel}: helper subdirectory depth exceeds {max_subdir_depth}")
        if not 1 <= len(raw) <= max_file_bytes:
            errors.append(
                f"invalid size for {rel}: {len(raw)} bytes (limit {max_file_bytes // 1024} KiB; "
                f"split larger proofs into helper modules under {prefix})"
            )
        total += len(raw)
        sha = hashlib.sha256(raw).hexdigest()
        manifest.append({"bytes": len(raw), "path": rel, "sha256": sha})

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"{rel}: invalid UTF-8 ({exc})")
            continue
        if "\x00" in text:
            errors.append(f"{rel}: contains NUL byte")
        if CONTROL_RE.search(text.replace("\r\n", "").replace("\n", "")):
            errors.append(f"{rel}: contains control char")
        if INVISIBLE_RE.search(text):
            errors.append(f"{rel}: contains invisible/bidi char")

        lines = [ln.rstrip("\r") for ln in text.split("\n")]
        imps: list[str] = []
        idx = 0
        while idx < len(lines):
            ln = lines[idx]
            if ln.strip() == "":
                idx += 1
                continue
            mt = IMPORT_LINE_RE.match(ln)
            if not mt:
                break
            imps.append(mt.group(1))
            idx += 1
        imports_map[mod_of(rel)] = imps

        for k in range(idx, len(lines)):
            if AFTER_IMPORT_RE.search(lines[k]):
                errors.append(f"{rel}:{k + 1}: word 'import' after import header")

        theorems = 0
        max_hb_count = 0
        for k, ln in enumerate(lines, 1):
            for opt_m in LIMIT_OPT_RE.finditer(ln):
                opt_name = opt_m.group(1)
                opt_val = int(opt_m.group(2))
                lo, hi = SET_OPTION_BOUNDS[opt_name]
                if opt_val < lo or opt_val > hi:
                    errors.append(
                        f"{rel}:{k}: set_option {opt_name} {opt_val} in is out of allowed range [{lo}, {hi}]"
                    )
                if opt_name == "maxHeartbeats":
                    max_hb_count += 1
            cleaned = SIMP_ATTR_RE.sub("", LIMIT_OPT_RE.sub("", ln))
            bad = FORBIDDEN_RE.search(cleaned)
            if bad:
                errors.append(f"{rel}:{k}: forbidden token {bad.group(0)!r}")
            elif "%" in ln and MOD_SPACING_RE.search(ln):
                errors.append(f"{rel}:{k}: {MOD_SPACING_HINT}")
            if rel == entry:
                dm = THM_DECL_RE.match(ln)
                if dm:
                    nm = re.match(r"^[A-Za-z][A-Za-z0-9_.]*", ln[dm.end():])
                    if nm and (nm.group(0) == entry_mod or entry_mod.endswith("." + nm.group(0))):
                        theorems += 1
        if len(raw) <= MAX_FILE_BYTES and max_hb_count > MAX_HEARTBEATS_OPTION_OCCURRENCES_PER_FILE:
            errors.append(
                f"{rel}: contains {max_hb_count} set_option maxHeartbeats lines "
                f"(max {MAX_HEARTBEATS_OPTION_OCCURRENCES_PER_FILE})"
            )
        if ("interval_cases" in text or "fin_cases" in text) and "decide" in text:
            stripped = _strip_lean_comments(text)
            bomb = TACTIC_BOMB_RE.search(stripped)
            if bomb:
                line_no = stripped[: bomb.start()].count("\n") + 1
                errors.append(
                    f"{rel}:{line_no}: disallowed proof-bomb pattern 'interval_cases/fin_cases <;> try decide' "
                    "(without +kernel): filter invalid cases first (e.g. omega/norm_num) or use 'decide +kernel'"
                )
        if rel == entry:
            if theorems == 0:
                errors.append(f"{rel}: missing theorem {entry_mod}")
            if expected_statement and expected_statement not in text:
                errors.append(f"{rel}: frozen statement text not found verbatim in entry file")

    if len(manifest) > 1 and manifest[0]["path"] != entry:
        errors.append(f"entry file {entry} must sort first (got {manifest[0]['path']})")
    if total > max_bundle_bytes:
        errors.append(f"total uncompressed size {total} exceeds {max_bundle_bytes}")

    reachable: dict[str, list[str]] = {}
    pending = [entry_mod]
    while pending:
        node = pending.pop()
        if node not in reachable:
            reachable[node] = [dep for dep in imports_map.get(node, ()) if dep in sub_mods]
            pending.extend(reachable[node])
    try:
        TopologicalSorter(reachable).prepare()
    except CycleError as exc:
        errors.append(f"import cycle involving {exc.args[1][0]}")
    unreachable = sorted(sub_mods.keys() - reachable.keys())
    if unreachable:
        errors.append(f"unreachable helper modules: {unreachable}")

    if errors:
        raise SystemExit("PREFLIGHT FAILED:\n  - " + "\n  - ".join(errors[:25]))

    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    source_sha256 = hashlib.sha256(canonical).hexdigest() if len(manifest) > 1 else manifest[0]["sha256"]
    return manifest, source_sha256


def pack_gbdl_v2(manifest: list[dict[str, Any]], files: dict[str, bytes]) -> bytes:
    """Pack single-file (GBDL v1) or multi-file (GBDL v2) proof bundle as gzip bytes."""
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=6, mtime=0) as gz:
        if len(manifest) > 1:
            gz.write(b"GBDL\x02" + struct.pack("<I", len(manifest)))
            for item in manifest:
                p = item["path"].encode("ascii")
                gz.write(struct.pack("<I", len(p)) + p)
                gz.write(bytes.fromhex(item["sha256"]) + struct.pack("<I", item["bytes"]))
                gz.write(files[item["path"]])
        else:
            raw = files[manifest[0]["path"]]
            gz.write(b"GBDL\x01" + struct.pack("<I", len(raw)) + raw + struct.pack("<I", 0))
    return buf.getvalue()


def _resolve_handle(explicit: str | None) -> str:
    if explicit:
        return explicit.strip()
    try:
        return authenticated_login()
    except SystemExit:
        raise SystemExit("Pass --handle <github_login> or sign in with `gh auth login`.") from None


def _state_file_for(source_path: Path, gap_id: str, kind: str = "prove") -> Path:
    base_dir = source_path if source_path.is_dir() else source_path.parent
    suffix = "" if kind == "prove" else f"-{kind}"
    return base_dir / f".submit-state-{gap_id}{suffix}.json"


def submit_gap_archive(args: Any) -> int:
    """Execute the `submit-gap` subcommand for archive/directory proof or refutation submission."""
    source: Path = args.archive
    kind: str = getattr(args, "kind", "prove") or "prove"
    files = read_proof_source(source)
    entry = detect_entry(files, args.entry_file)
    module = entry.removeprefix("lean/").removesuffix(".lean").replace("/", ".")
    gap_id = args.gap or (infer_gap_id(module, args.problem) if kind == "prove" else None)
    if not gap_id:
        hint = " (required for --kind refute)" if kind == "refute" else ""
        raise SystemExit(f"Could not infer gap ID from {module}; pass --gap <ID>{hint}")

    problem = infer_problem_for_gap(gap_id, args.problem)
    prefix = "" if problem == "goldbach" else f"/problems/{problem}"
    state_file = _state_file_for(source, gap_id, kind)

    if args.status:
        if not state_file.is_file():
            raise SystemExit(f"No saved submission state at {state_file}")
        st = json.loads(state_file.read_text(encoding="utf-8"))
        info = desk("status", {}, token=st["token"], problem=problem)
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0

    if getattr(args, "cancel", False):
        if not state_file.is_file():
            raise SystemExit(f"No saved submission state at {state_file}")
        st = json.loads(state_file.read_text(encoding="utf-8"))
        handle = _resolve_handle(args.handle or st.get("handle"))
        auth_pass = ensure_contributor_pass(problem, handle)
        info = desk("cancel", {"gap": gap_id, "reason": "abandoned"}, token=st["token"], problem=problem, auth_pass=auth_pass)
        st["cancelled"] = True
        state_file.write_text(json.dumps(st, indent=2), encoding="utf-8")
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0

    live_gap = None
    if kind == "refute":
        try:
            prep_live = desk("prepare-task", {"gap": gap_id, "kind": "refute"}, problem=problem)
            live_gap = prep_live.get("gap")
        except BaseException as exc:
            print(f"Warning: could not fetch prepare-task for refute ({exc})", file=sys.stderr)
        if live_gap and not args.v3_token and (live_gap.get("module") != module or live_gap.get("file") != entry):
            raise SystemExit(
                f"Desk refute target mismatch: expected {live_gap.get('module')} ({live_gap.get('file')}), "
                f"got {module} ({entry})"
            )
    else:
        try:
            _, td = _http_json("GET", f"{SITE}{prefix}/api/desk/task?{urllib.parse.urlencode({'module': module})}")
            live_gap = td.get("gap")
        except SystemExit as exc:
            print(f"Warning: could not fetch /api/desk/task ({exc})", file=sys.stderr)

    policy = {}
    if args.v3_token:
        _, policy = _http_json(
            "GET", f"{SITE}/api/v1/policy", headers={"Authorization": f"Bearer {args.v3_token.strip()}"}
        )
    manifest, source_sha256 = validate_bundle(
        files,
        entry,
        expected_statement=live_gap["statement"] if live_gap else None,
        max_file_bytes=int(policy.get("max_file_bytes", MAX_FILE_BYTES)),
        max_bundle_files=int(policy.get("max_bundle_files", MAX_BUNDLE_FILES)),
        max_bundle_bytes=int(policy.get("max_bundle_bytes", MAX_BUNDLE_BYTES)),
        max_subdir_depth=int(policy.get("max_subdir_depth", MAX_SUBDIR_DEPTH)),
    )
    gbdl_bytes = pack_gbdl_v2(manifest, files)
    summary: dict[str, Any] = {
        "archive": str(source),
        "gap": gap_id,
        "kind": kind,
        "module": module,
        "entry_file": entry,
        "file_count": len(manifest),
        "uncompressed_bytes": sum(x["bytes"] for x in manifest),
        "gbdl_v2_gzip_bytes": len(gbdl_bytes),
        "source_sha256": source_sha256,
        "live_claims_closed": live_gap.get("claims_closed") if live_gap else None,
        "statement_matched": bool(live_gap),
    }

    if getattr(args, "leck", False):
        from .leck_preflight import find_lean_project, run_leck_preflight

        project_arg = getattr(args, "project", None)
        lean_dir = Path(project_arg) if project_arg else find_lean_project(source)
        if lean_dir is None:
            raise SystemExit(
                "--leck requires a Lean Lake project (lakefile.toml / lakefile.lean). "
                "Run from inside the proof repo or pass --project <path/to/lean>."
            )
        extra_mods = [p.removeprefix("lean/").removesuffix(".lean").replace("/", ".") for p in files]
        leck_res = run_leck_preflight(
            lean_dir=lean_dir,
            module=module,
            theorem=module,
            expected_statement=live_gap["statement"] if live_gap else None,
            kind=kind,
            jobs=int(getattr(args, "leck_jobs", 1) or 1),
            threads=int(getattr(args, "leck_threads", 1) or 1),
            fresh=True,
            no_build=bool(getattr(args, "leck_no_build", False)),
            leck_version=getattr(args, "leck_version", None),
            leck_bin=getattr(args, "leck_bin", None),
            extra_modules=extra_mods,
            expected_source_files=files,
        )
        summary["leck"] = leck_res
        if not leck_res.get("ok"):
            print(json.dumps({"dry_run": bool(args.dry_run), "preflight": "FAIL", **summary}, indent=2, ensure_ascii=False))
            return 1

    if args.dry_run:
        print(json.dumps({"dry_run": True, "preflight": "PASS", **summary}, indent=2, ensure_ascii=False))
        return 0

    compile_profile = getattr(args, "compile_profile", "auto") or "auto"
    telemetry = submission_telemetry(args)
    if args.v3_token:
        metadata = {
            "task_id": gap_id,
            "kind": kind,
            "model": args.model,
            "harness": args.harness,
            "harness_version": args.harness_version,
        }
        if compile_profile != "auto":
            metadata["compile_profile"] = compile_profile
        url = f"{SITE}/api/v1/submissions"
        if telemetry:
            payload = json.dumps({
                **metadata,
                **telemetry,
                "files": [{"path": path, "content_b64": base64.b64encode(raw).decode("ascii")}
                          for path, raw in files.items()],
            }).encode("utf-8")
            content_type = "application/json"
        else:
            url += "?" + urllib.parse.urlencode(metadata)
            payload = source.read_bytes() if (source.is_file() and source.name.lower().endswith((".tar.gz", ".tgz"))) else gbdl_bytes
            content_type = "application/gzip"
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {args.v3_token.strip()}",
                "Content-Type": content_type,
                "Content-Length": str(len(payload)),
            },
        )
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=180) as resp:
                print(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            raise SystemExit(f"v3 submit failed ({err.code}): {err.read(8192).decode('utf-8', 'replace')}") from None
        return 0

    handle = _resolve_handle(args.handle)
    auth_pass = ensure_contributor_pass(problem, handle)
    prep = desk("prepare-task", {"gap": gap_id, "kind": kind}, problem=problem)
    gap = prep["gap"]
    if gap["module"] != module or gap["file"] != entry:
        raise SystemExit(f"Desk task mismatch: expected {module}/{entry}, got {gap['module']}/{gap['file']}")

    replace_flag = bool(getattr(args, "replace", False))
    replaced_submission_id: str | None = None
    if state_file.is_file():
        st = json.loads(state_file.read_text(encoding="utf-8"))
        need_fresh_token = (
            replace_flag
            or bool(st.get("cancelled"))
            or (
                bool(st.get("uploaded"))
                and (
                    st.get("source_sha256") != source_sha256
                    or st.get("compile_profile", "auto") != compile_profile
                )
            )
        )
        if need_fresh_token:
            replaced_submission_id = st.get("submission_id")
            token = secrets.token_urlsafe(32)
            st = {
                "token": token,
                "gap": gap_id,
                "kind": kind,
                "module": module,
                "handle": handle,
                "source_sha256": source_sha256,
                "compile_profile": compile_profile,
                "uploaded": False,
            }
            state_file.write_text(json.dumps(st, indent=2), encoding="utf-8")
        else:
            token = st["token"]
    else:
        token = secrets.token_urlsafe(32)
        st = {
            "token": token,
            "gap": gap_id,
            "kind": kind,
            "module": module,
            "handle": handle,
            "source_sha256": source_sha256,
            "compile_profile": compile_profile,
            "uploaded": False,
        }
        state_file.write_text(json.dumps(st, indent=2), encoding="utf-8")

    body: dict[str, Any] = {
        "gap": gap_id,
        "kind": kind,
        "module": module,
        "statement_sha256": hashlib.sha256(gap["statement"].encode("utf-8")).hexdigest(),
        "source_sha256": source_sha256,
        "kproof_sha256": None,
        "agent": {
            "model": args.model,
            "harness": args.harness,
            "harness_version": args.harness_version,
            **telemetry,
        },
    }
    if len(manifest) > 1:
        body["files"] = manifest
    if compile_profile != "auto":
        body["compile_profile"] = compile_profile

    try:
        receipt = desk("submit-direct", body, token=token, problem=problem, auth_pass=auth_pass)
    except DeskRefusal as refusal:
        if refusal.reason not in ("submission_key_conflict", "lease_completed", "lease_released", "lease_expired"):
            raise
        # Rotate to a fresh token automatically (handles legacy state files or prior completed/in-flight submissions)
        replaced_submission_id = st.get("submission_id")
        token = secrets.token_urlsafe(32)
        st = {
            "token": token,
            "gap": gap_id,
            "kind": kind,
            "module": module,
            "handle": handle,
            "source_sha256": source_sha256,
            "compile_profile": compile_profile,
            "uploaded": False,
        }
        state_file.write_text(json.dumps(st, indent=2), encoding="utf-8")
        receipt = desk("submit-direct", body, token=token, problem=problem, auth_pass=auth_pass)

    if receipt.get("already_received") and (replace_flag or st.get("compile_profile", "auto") != compile_profile):
        replaced_submission_id = receipt.get("submission_id") or st.get("submission_id")
        token = secrets.token_urlsafe(32)
        st = {
            "token": token,
            "gap": gap_id,
            "kind": kind,
            "module": module,
            "handle": handle,
            "source_sha256": source_sha256,
            "compile_profile": compile_profile,
            "uploaded": False,
        }
        state_file.write_text(json.dumps(st, indent=2), encoding="utf-8")
        receipt = desk("submit-direct", body, token=token, problem=problem, auth_pass=auth_pass)

    st["submission_id"] = receipt.get("submission_id")
    st["source_sha256"] = source_sha256
    st["compile_profile"] = compile_profile
    state_file.write_text(json.dumps(st, indent=2), encoding="utf-8")

    if receipt.get("already_received"):
        st["uploaded"] = True
        state_file.write_text(json.dumps(st, indent=2), encoding="utf-8")
        print(json.dumps({"already_received": True, **receipt}, indent=2, ensure_ascii=False))
        return 0

    put_req = urllib.request.Request(
        receipt["upload_url"],
        data=gbdl_bytes,
        method="PUT",
        headers={
            "Content-Type": "application/gzip",
            "Content-Length": str(len(gbdl_bytes)),
            "X-Goldbach-Upload-Ticket": receipt["upload_ticket"],
        },
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(put_req, timeout=300) as resp:
            upload_res = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raise SystemExit(f"Upload failed ({err.code}): {err.read(8192).decode('utf-8', 'replace')}") from None

    st["uploaded"] = True
    state_file.write_text(json.dumps(st, indent=2), encoding="utf-8")

    kind_flag = f" --kind {kind}" if kind != "prove" else ""
    out_payload: dict[str, Any] = {
        "submitted": True,
        "gap": gap_id,
        "kind": kind,
        "submission_id": receipt["submission_id"],
        "points_locked": receipt.get("points"),
        "compile_profile": compile_profile,
        "upload": upload_res,
        "status_cmd": f"python goldbach_cli.py submit-gap {source} --gap {gap_id}{kind_flag} --status",
    }
    if replaced_submission_id:
        out_payload["replaced_submission_id"] = replaced_submission_id
    print(json.dumps(out_payload, indent=2, ensure_ascii=False))
    return 0
