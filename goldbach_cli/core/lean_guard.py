"""Lean 4 submission file collection, GBDL v2 bundling, and local static preflight."""

from __future__ import annotations

import gzip
import hashlib
import re
import struct
from pathlib import Path
from typing import Any

IMPORT_LINE_RE = re.compile(r"^\s*import\s+([A-Za-z0-9_.]+)\s*$")
THEOREM_DECL_RE = re.compile(r"(?m)^\s*(?:private\s+|protected\s+)?theorem\s+[A-Za-z0-9_']+")
ALLOWED_ATTR_RE = re.compile(r"@\[(?:local\s+)?simp\]")
ALLOWED_SET_OPTION_RE = re.compile(
    r"set_option\s+(?:maxRecDepth|maxHeartbeats|synthInstance\.maxSize|synthInstance\.maxHeartbeats)\s+\d+\s+in\b"
)
INVISIBLE_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")

DEFAULT_ALLOWED_PREFIXES = (
    "Mathlib",
    "Main",
    "Statements",
    "Lib.",
    "New.",
    "ResearchSupport.Defs",
)


class PreflightInputError(ValueError):
    """Raised when submission files cannot be collected from disk."""


def collect_submission_files(source_path: Path, entry_file: str) -> dict[str, bytes]:
    """Read a single .lean file or a directory of .lean files into {relpath: bytes}."""
    p = source_path.resolve()
    if not p.exists():
        raise PreflightInputError(f"Path does not exist: {source_path}")
    if p.is_file():
        return {entry_file: p.read_bytes()}

    entry_name = Path(entry_file).name
    entry_stem = Path(entry_file).stem
    entry_prefix = entry_file[: -len(".lean")] + "/"

    lean_files = sorted(f for f in p.rglob("*.lean") if f.is_file())
    if not lean_files:
        raise PreflightInputError(f"No .lean files found under {source_path}")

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
        return files

    exact = p / entry_file
    if exact.is_file():
        files[entry_file] = exact.read_bytes()
        helper_dir = exact.with_suffix("")
        if helper_dir.is_dir():
            for f in sorted(helper_dir.rglob("*.lean")):
                if f.is_file():
                    files[f.relative_to(p).as_posix()] = f.read_bytes()
        return files

    raise PreflightInputError(
        f"Directory {source_path} must contain {entry_name} (entry file) or {entry_file}"
    )


def pack_gbdl_v2(files: dict[str, bytes]) -> bytes:
    """Pack {relpath: bytes} into gzip-compressed GBDL v2 binary archive."""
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
    """Client-side static preflight driven dynamically by GET /api/v1/policy."""
    errors: list[str] = []
    max_file = int(policy_doc.get("max_file_bytes", 2 * 1024 * 1024))
    max_bundle = int(policy_doc.get("max_bundle_bytes", 8 * 1024 * 1024))
    max_files = int(policy_doc.get("max_bundle_files", 64))
    max_closure = int(policy_doc.get("max_outside_closure", 32))
    prefixes = tuple(policy_doc.get("always_allowed_import_prefixes") or DEFAULT_ALLOWED_PREFIXES)
    forb_patterns = policy_doc.get("forbidden_patterns") or []
    forb_re = re.compile("|".join(forb_patterns)) if forb_patterns else None
    attr_re = re.compile(policy_doc["allowed_attr_pattern"]) if policy_doc.get("allowed_attr_pattern") else ALLOWED_ATTR_RE
    opt_re = (
        re.compile(policy_doc["allowed_set_option_pattern"])
        if policy_doc.get("allowed_set_option_pattern")
        else ALLOWED_SET_OPTION_RE
    )
    invis_re = (
        re.compile(policy_doc["invisible_char_pattern"])
        if policy_doc.get("invisible_char_pattern")
        else INVISIBLE_CHAR_RE
    )

    if len(files) > max_files:
        errors.append(f"too many files ({len(files)} > {max_files})")
    if kind != "prove" and len(files) > 1:
        errors.append(f"kind={kind} only accepts a single file")
    total = sum(len(v) for v in files.values())
    if total > max_bundle:
        errors.append(f"total size {total} exceeds {max_bundle}")

    bundle_mods = {
        ".".join(Path(p).with_suffix("").parts[1:])
        for p in files
        if Path(p).parts[:1] == ("lean",) and p.endswith(".lean")
    }
    task_imp_set = set(task_imports)
    ext_community: set[str] = set()

    for relpath, raw in sorted(files.items()):
        if not raw:
            errors.append(f"{relpath}: empty file")
            continue
        if len(raw) > max_file:
            errors.append(f"{relpath}: exceeds {max_file} bytes")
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

    if len(ext_community) > max_closure:
        errors.append(f"community imports ({len(ext_community)}) exceed cap {max_closure}")
    return errors
