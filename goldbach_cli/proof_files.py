"""Read one bounded snapshot of Lean sources for both submission clients."""

from __future__ import annotations

import io
import stat
import tarfile
import zipfile
import zlib
from pathlib import Path
from typing import BinaryIO
from collections.abc import Callable


MAX_FILE_BYTES = 128 * 1024
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
MAX_BUNDLE_FILES = 128
MAX_SUBDIR_DEPTH = 3


def write_prepared_template(destination, entry_file, template):
    """Write only the Lean text, without shell encoding or newline conversion."""
    out = Path(destination)
    if out.is_dir():
        out = out / Path(entry_file).name
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(template)
    except FileExistsError:
        raise SystemExit(f"{out} already exists. Choose a new --out path to preserve your proof.") from None
    return out


def policy_limit(policy, key, default, *, minimum=1):
    value = policy.get(key, default)
    if type(value) is not int or value < minimum:
        raise SystemExit(f"Invalid {key} in server policy. Check the selected site before submitting.")
    return value


def _member_path(name: str) -> str:
    rel = name.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    if any(part in ("", ".", "..") or ":" in part for part in rel.split("/")):
        raise SystemExit(f"Invalid proof bundle path: {name!r}")
    if not rel.endswith(".lean"):
        raise SystemExit(f"Unexpected file {name!r}. Include only the Lean entry and its .lean helpers.")
    return rel


def case_collision_path(paths) -> tuple[str, str] | None:
    """Return the first pair of distinct paths colliding case-insensitively (file or parent dir)."""
    seen_files: dict[str, str] = {}
    seen_dirs: dict[str, str] = {}
    for raw in paths:
        rel = str(raw).replace("\\", "/")
        folded = rel.casefold()
        existing = seen_files.get(folded)
        if existing is not None and existing != rel:
            return (existing, rel)
        seen_files[folded] = rel
        parts = rel.split("/")
        for depth in range(1, len(parts)):
            parent = "/".join(parts[:depth])
            pfolded = parent.casefold()
            existing_dir = seen_dirs.get(pfolded)
            if existing_dir is not None and existing_dir != parent:
                return (existing_dir, parent)
            seen_dirs[pfolded] = parent
    return None


def _entry_path(path: Path) -> str:
    for candidate in (path.as_posix(), path.resolve().as_posix()):
        pos = candidate.rfind("lean/Conjectures/")
        if pos != -1 and (not pos or candidate[pos - 1] == "/"):
            return candidate[pos:]
    raise SystemExit(f"Could not infer bundle path under lean/Conjectures/ from {path}. "
                     "Pass --gap ID or --entry-file lean/Conjectures/<Problem>/<Entry>.lean.")


def read_proof_source(
    path: Path, *, explicit_entry: str | None = None, policy: dict | None = None,
    names_only: bool = False, target_layout: bool = False, tar_bytes: bytes | None = None,
) -> dict[str, bytes]:
    """Map file, structured bundle or v3 project/flat directory to unambiguous module paths."""
    if path.is_symlink():
        raise SystemExit(f"Symlink source is not supported: {path}")
    if not path.exists():
        raise SystemExit(f"Source path does not exist: {path}")
    policy = policy or {}
    count_limit = policy_limit(policy, "max_bundle_files", MAX_BUNDLE_FILES)
    file_limit = policy_limit(policy, "max_file_bytes", MAX_FILE_BYTES)
    total_limit = policy_limit(policy, "max_bundle_bytes", MAX_BUNDLE_BYTES)
    files: dict[str, bytes] = {}
    seen_folded: dict[str, str] = {}
    seen_dirs: dict[str, str] = {}
    total = 0

    def add(name: str, size: int, opener: Callable[[], BinaryIO]) -> None:
        nonlocal total
        rel = _member_path(name)
        if rel in files:
            raise SystemExit(f"Duplicate bundle path: {rel}. Keep just one source for each module.")
        folded = rel.casefold()
        existing_rel = seen_folded.get(folded)
        if existing_rel is not None and existing_rel != rel:
            raise SystemExit(
                f"Case-insensitive bundle path collision between {existing_rel!r} and {rel!r}. "
                "Use distinct filenames that do not differ only by letter case."
            )
        parts = rel.split("/")
        for depth in range(1, len(parts)):
            parent = "/".join(parts[:depth])
            pfolded = parent.casefold()
            existing_dir = seen_dirs.get(pfolded)
            if existing_dir is not None and existing_dir != parent:
                raise SystemExit(
                    f"Case-insensitive bundle directory collision between {existing_dir!r} and {parent!r}. "
                    "Use consistent directory casing."
                )
            seen_dirs[pfolded] = parent
        seen_folded[folded] = rel
        if names_only:
            files[rel] = b""
            return
        if len(files) >= count_limit:
            raise SystemExit(f"Too many proof files (limit {count_limit})")
        if not 0 < size <= file_limit:
            raise SystemExit(f"Invalid size for {rel}: {size} bytes (limit {file_limit} bytes). "
                             "Split large proofs into helper modules.")
        total += size
        if total > total_limit:
            raise SystemExit(f"Total uncompressed proof size exceeds {total_limit} bytes")
        with opener() as source:
            data = source.read(size + 1)
        if len(data) != size:
            raise SystemExit(f"Size changed or source truncated while reading {rel}. Check the source and retry.")
        files[rel] = data

    def local(item: Path, rel: str, root: Path) -> None:
        if item.is_symlink() or not item.resolve().is_relative_to(root):
            raise SystemExit(f"Symlink or path outside source directory: {item}")
        if not item.is_file():
            raise SystemExit(f"Expected a regular Lean source: {item}")
        add(rel, item.stat().st_size, lambda: item.open("rb"))

    try:
        name = path.name.lower()
        if path.is_dir():
            root = path.resolve()
            if target_layout and explicit_entry:
                # A complete proof checkout may hold thousands of unrelated files.
                entry = _member_path(explicit_entry)
                flat = path / Path(entry).name
                exact = path / entry
                if exact != flat and flat.is_file() and exact.is_file():
                    raise SystemExit(f"Ambiguous source directory. It contains both {entry} and {flat.name}.")
                if exact != flat and exact.is_file():
                    local(exact, entry, root)
                    helpers = exact.with_suffix("")
                    if helpers.is_symlink():
                        raise SystemExit(f"Symlink helper directory is not supported: {helpers}")
                    if helpers.is_dir():
                        for item in helpers.rglob("*.lean"):
                            local(item, item.relative_to(path).as_posix(), root)
                elif flat.is_file():
                    local(flat, entry, root)
                    for item in path.rglob("*.lean"):
                        if item != flat:
                            rel = item.relative_to(path).as_posix().removeprefix(flat.stem + "/")
                            local(item, entry[:-5] + "/" + rel, root)
                else:
                    raise SystemExit(f"Directory {path} must contain {flat.name} or {entry}")
            else:
                for item in path.rglob("*.lean"):
                    local(item, item.relative_to(path).as_posix(), root)
        elif not path.is_file():
            raise SystemExit(f"Expected a regular source file or directory: {path}")
        elif name.endswith(".lean"):
            local(path, explicit_entry or _entry_path(path), path.parent.resolve())
        elif name.endswith(".zip"):
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    mode = info.external_attr >> 16
                    if stat.S_IFMT(mode) and not stat.S_ISREG(mode):
                        raise SystemExit(f"Unsupported non-regular zip entry: {info.filename!r}")
                    add(info.filename, info.file_size, lambda member=info: archive.open(member))
        elif name.endswith((".tar.gz", ".tgz")):
            with tarfile.open(name=path, fileobj=io.BytesIO(tar_bytes) if tar_bytes is not None else None,
                              mode="r:gz") as archive:
                for info in archive:
                    if info.isdir():
                        continue
                    if not info.isfile() or info.issparse():
                        raise SystemExit(f"Unsupported non-regular tar entry: {info.name!r}")
                    add(info.name, info.size, lambda member=info: archive.extractfile(member))
        else:
            raise SystemExit("Source must be a .lean file, a directory, or a .tar.gz / .tgz / .zip archive")
    except (OSError, EOFError, RuntimeError, ValueError, tarfile.TarError, zipfile.BadZipFile, zlib.error) as exc:
        raise SystemExit(f"Cannot read proof source {path}: {exc}") from None
    if not files:
        raise SystemExit(f"No .lean files found in {path}")
    return dict(sorted(files.items()))
