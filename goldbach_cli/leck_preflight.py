"""Multi-platform `leck` binary auto-installer and local Lean 4 kernel preflight.

Zero external dependencies (Python 3.10+ stdlib only).

Capabilities:
  1. Auto-detect host platform (`linux-x86_64`, `windows-x86_64`, `macos-arm64`),
     download the matching `Goldbach-Proofs/leck` GitHub Release archive + `.sha256`,
     verify the SHA-256 checksum strictly, and unpack `leck` + `leck-worker` into the
     local cache directory (`%LOCALAPPDATA%\\goldbach\\leck` on Windows or
     `~/.cache/goldbach/leck` on Unix).
  2. Run local Lean 4 kernel verification (`leck match` / `leck inspect` / `leck verify`)
     against either a Goldbach Lake workspace (using a CI-parity `prepared.json` with
     Mathlib / ResearchSupport.Defs / GRH baseline so only user/community modules are
     replayed) or a general standalone Lake project.
  3. Enforce the Goldbach axiom allowlist (`propext`, `Classical.choice`, `Quot.sound`)
     and frozen statement verification (`¬ (...)` for `--kind refute`) before upload.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from .config import SITE, infer_problem_for_gap
from .http_auth import NoRedirect, desk

DEFAULT_LECK_VERSION = "0.5.3"
LECK_GITHUB_REPO = "Goldbach-Proofs/leck"
ALLOWED_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})

_IMPORT_LINE_RE = re.compile(r"^import ([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*)[ \t]*$")
_GRH_IMPORT_RE = re.compile(r"^(?:Main|Statements|Lib(?:\.|$)|New(?:\.|$)|ResearchSupport\.GRH(?:$|Source\.))")
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")

_BASELINE_PREFIXES = (
    "Init",
    "Lean",
    "Std",
    "Batteries",
    "Mathlib",
    "Qq",
    "Aesop",
    "ProofWidgets",
    "ImportGraph",
    "Plausible",
    "Main",
    "Statements",
    "Lib",
    "New",
)


def _exe_suffix() -> str:
    return ".exe" if os.name == "nt" else ""


def detect_host_target() -> tuple[str, str]:
    """Return `(rust_target_triple, archive_ext)` for the current host OS/arch."""
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if sys_name == "linux" and machine in ("x86_64", "amd64"):
        return "x86_64-unknown-linux-gnu", "tar.gz"
    if sys_name == "windows" and machine in ("amd64", "x86_64"):
        return "x86_64-pc-windows-msvc", "zip"
    if sys_name == "darwin" and machine in ("arm64", "aarch64"):
        return "aarch64-apple-darwin", "tar.gz"
    raise SystemExit(
        f"Unsupported host platform for prebuilt leck binaries: {platform.system()} / {platform.machine()}. "
        "Supported prebuilt targets: Linux x86_64, Windows x86_64, macOS arm64. "
        "You can build leck from source and pass --leck-bin <path> (or set GOLDBACH_LECK_BIN)."
    )


def default_leck_cache_root() -> Path:
    """Return the per-user cache root for downloaded leck binaries and replay records."""
    override = os.environ.get("GOLDBACH_LECK_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            return Path(local_app) / "goldbach" / "leck"
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "goldbach" / "leck"


def release_download_base_url(version: str) -> str:
    """Return the base URL serving `leck-v<version>-<target>.<ext>` and `.sha256`."""
    ver = version.lstrip("v").strip()
    custom = os.environ.get("GOLDBACH_LECK_RELEASE_URL", "").strip().rstrip("/")
    if custom:
        if "{version}" in custom:
            return custom.format(version=ver)
        return f"{custom}/v{ver}"
    return f"https://github.com/{LECK_GITHUB_REPO}/releases/download/v{ver}"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _parse_sha256_file(text: str, expected_filename: str) -> str:
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2 and _HEX64_RE.fullmatch(parts[0]):
            fname = parts[-1].lstrip("*")
            if fname == expected_filename or Path(fname).name == expected_filename:
                return parts[0].lower()
        elif len(parts) == 1 and _HEX64_RE.fullmatch(parts[0]):
            return parts[0].lower()
    raise SystemExit(f"Could not parse SHA-256 digest for {expected_filename!r} from checksum file.")


def _download_bytes(url: str, *, timeout: int = 120) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "goldbach-proofs-cli/leck-installer"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as err:
        raise SystemExit(f"Failed to download {url}: HTTP {err.code} {err.reason}") from None
    except urllib.error.URLError as err:
        raise SystemExit(f"Failed to download {url}: {err.reason}") from None


def _download_file(url: str, dst: Path, *, timeout: int = 300) -> None:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "goldbach-proofs-cli/leck-installer"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, dst.open("wb") as out:
            shutil.copyfileobj(resp, out, length=256 * 1024)
    except urllib.error.HTTPError as err:
        raise SystemExit(f"Failed to download {url}: HTTP {err.code} {err.reason}") from None
    except urllib.error.URLError as err:
        raise SystemExit(f"Failed to download {url}: {err.reason}") from None


def _safe_extract_archive(archive_path: Path, dest_dir: Path, ext: str) -> None:
    dest_resolved = dest_dir.resolve()
    if ext == "zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                rel = Path(info.filename)
                if rel.is_absolute() or ".." in rel.parts:
                    raise SystemExit(f"Refusing unsafe zip member path: {info.filename!r}")
                target = (dest_resolved / rel).resolve()
                if target != dest_resolved and dest_resolved not in target.parents:
                    raise SystemExit(f"Refusing zip path traversal: {info.filename!r}")
            zf.extractall(dest_resolved)
    elif ext == "tar.gz":
        with tarfile.open(archive_path, "r:gz") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk():
                    raise SystemExit(f"Refusing symlink/hardlink in leck archive: {member.name!r}")
                rel = Path(member.name)
                if rel.is_absolute() or ".." in rel.parts:
                    raise SystemExit(f"Refusing unsafe tar member path: {member.name!r}")
                target = (dest_resolved / rel).resolve()
                if target != dest_resolved and dest_resolved not in target.parents:
                    raise SystemExit(f"Refusing tar path traversal: {member.name!r}")
            tf.extractall(dest_resolved)
    else:
        raise SystemExit(f"Unsupported leck archive extension: {ext}")


def _find_extracted_bins(install_dir: Path) -> tuple[Path, Path] | None:
    suffix = _exe_suffix()
    leck_name = f"leck{suffix}"
    worker_name = f"leck-worker{suffix}"
    candidates = [install_dir / "bin", *sorted(install_dir.glob("leck-*/bin"))]
    for bin_dir in candidates:
        leck_bin = bin_dir / leck_name
        worker_bin = bin_dir / worker_name
        if leck_bin.is_file() and worker_bin.is_file():
            return leck_bin, worker_bin
    return None


def _ensure_executable(path: Path) -> None:
    if os.name != "nt":
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def resolve_explicit_leck(leck_bin_arg: str | Path) -> tuple[Path, Path]:
    """Resolve an explicit `--leck-bin` / `GOLDBACH_LECK_BIN` executable and its sibling worker."""
    leck_path = Path(leck_bin_arg).expanduser()
    if not leck_path.is_file():
        found = shutil.which(str(leck_bin_arg))
        if found:
            leck_path = Path(found)
        else:
            raise SystemExit(f"Explicit leck binary not found: {leck_bin_arg}")
    leck_path = leck_path.resolve()
    worker_env = os.environ.get("LECK_WORKER", "").strip()
    if worker_env and Path(worker_env).is_file():
        worker_path = Path(worker_env).resolve()
    else:
        sibling = leck_path.parent / f"leck-worker{_exe_suffix()}"
        if sibling.is_file():
            worker_path = sibling
        else:
            found_w = shutil.which(f"leck-worker{_exe_suffix()}")
            if not found_w:
                raise SystemExit(
                    f"Matching leck-worker not found next to {leck_path} or on PATH. "
                    "Place leck-worker alongside leck or set LECK_WORKER."
                )
            worker_path = Path(found_w).resolve()
    return leck_path, worker_path


def ensure_leck_binary(
    *,
    version: str | None = None,
    force: bool = False,
    leck_bin: str | Path | None = None,
    cache_root: Path | None = None,
    quiet: bool = False,
) -> tuple[Path, Path, str]:
    """Ensure `leck` and `leck-worker` are available locally, auto-downloading if needed.

    Returns `(leck_bin_path, leck_worker_path, resolved_version)`.
    """
    explicit = leck_bin or os.environ.get("GOLDBACH_LECK_BIN", "").strip()
    if explicit and not force:
        lb, wb = resolve_explicit_leck(explicit)
        return lb, wb, "custom"

    ver = (version or os.environ.get("GOLDBACH_LECK_VERSION") or DEFAULT_LECK_VERSION).lstrip("v").strip()
    target, ext = detect_host_target()
    root = cache_root or default_leck_cache_root()
    install_dir = root / f"v{ver}-{target}"

    if not force:
        existing = _find_extracted_bins(install_dir)
        if existing is not None:
            return existing[0], existing[1], ver

    archive_name = f"leck-v{ver}-{target}.{ext}"
    sha_name = f"{archive_name}.sha256"
    base_url = release_download_base_url(ver)
    archive_url = f"{base_url}/{archive_name}"
    sha_url = f"{base_url}/{sha_name}"

    root.mkdir(parents=True, exist_ok=True)
    if not quiet:
        print(f"[leck] Downloading {archive_name} from {base_url} ...", file=sys.stderr)

    sha_text = _download_bytes(sha_url, timeout=60).decode("utf-8", errors="replace")
    expected_sha = _parse_sha256_file(sha_text, archive_name)

    staging_dir = Path(tempfile.mkdtemp(prefix=f".leck-dl-v{ver}-", dir=root))
    try:
        archive_path = staging_dir / archive_name
        _download_file(archive_url, archive_path, timeout=300)
        actual_sha = _sha256_file(archive_path)
        if actual_sha != expected_sha:
            raise SystemExit(
                f"SHA-256 mismatch for {archive_name}: expected {expected_sha}, got {actual_sha}"
            )
        unpack_dir = staging_dir / "unpacked"
        unpack_dir.mkdir(parents=True, exist_ok=True)
        _safe_extract_archive(archive_path, unpack_dir, ext)
        bins = _find_extracted_bins(unpack_dir)
        if bins is None:
            raise SystemExit(f"Downloaded archive {archive_name} did not contain bin/leck and bin/leck-worker.")
        _ensure_executable(bins[0])
        _ensure_executable(bins[1])
        kernel_bin = bins[0].parent / f"leck-kernel{_exe_suffix()}"
        if kernel_bin.is_file():
            _ensure_executable(kernel_bin)

        if install_dir.exists():
            shutil.rmtree(install_dir, ignore_errors=True)
        shutil.move(str(unpack_dir), str(install_dir))
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)

    final_bins = _find_extracted_bins(install_dir)
    if final_bins is None:
        raise SystemExit(f"Failed to locate installed leck binaries under {install_dir}")
    if not quiet:
        print(f"[leck] Installed v{ver} ({target}) -> {final_bins[0]}", file=sys.stderr)
    return final_bins[0], final_bins[1], ver


def find_lean_project(start: Path | None = None) -> Path | None:
    """Locate the Lean 4 Lake project directory (`lakefile.toml` or `lakefile.lean`)."""
    candidates: list[Path] = []
    if start is not None:
        p = start.expanduser().resolve()
        if p.is_file():
            p = p.parent
        candidates.extend([p, p / "lean"])
        candidates.extend(p.parents)
    cwd = Path.cwd().resolve()
    candidates.extend([cwd, cwd / "lean", *cwd.parents])

    seen: set[Path] = set()
    for cand in candidates:
        if cand in seen or not cand.is_dir():
            continue
        seen.add(cand)
        if (cand / "lakefile.toml").is_file() or (cand / "lakefile.lean").is_file():
            return cand
        if (cand / "lean" / "lakefile.toml").is_file() or (cand / "lean" / "lakefile.lean").is_file():
            return cand / "lean"
    return None


def discover_lake_olean_dirs(lean_dir: Path) -> list[Path]:
    """Return `.lake/build/lib/lean` and package `.olean` directories under `lean_dir`."""
    dirs: list[Path] = []
    root_lib = lean_dir / ".lake" / "build" / "lib" / "lean"
    if root_lib.is_dir():
        dirs.append(root_lib)
    pkgs = lean_dir / ".lake" / "packages"
    if pkgs.is_dir():
        for p in sorted(pkgs.glob("*/.lake/build/lib/lean")):
            if p.is_dir():
                dirs.append(p)
    # Keep package precedence from the lexical paths. Resolve each directory
    # once so every .olean lookup need not cross a mount to follow a symlink
    # (e.g. a WSL checkout on /mnt/c with packages in the Linux filesystem).
    return [d.resolve() for d in dirs]


def _parse_imports(lean_file: Path) -> list[str]:
    imports: list[str] = []
    try:
        text = lean_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return imports
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if line.strip() == "":
            continue
        m = _IMPORT_LINE_RE.match(line)
        if not m:
            break
        imports.append(m.group(1))
    return imports


def _is_baseline_module(mod: str) -> bool:
    if mod == "ResearchSupport.Defs":
        return True
    first = mod.split(".", 1)[0]
    return first in _BASELINE_PREFIXES


def _module_to_lean_path(lean_dir: Path, mod: str) -> Path:
    return lean_dir.joinpath(*mod.split(".")).with_suffix(".lean")


def _module_to_olean_path(lean_dir: Path, mod: str) -> Path:
    return (lean_dir / ".lake" / "build" / "lib" / "lean").joinpath(*mod.split(".")).with_suffix(".olean")


def collect_local_module_closure(lean_dir: Path, entry_module: str) -> tuple[list[str], bool]:
    """Walk transitive local imports from `entry_module` inside `lean_dir`.

    Returns `(ordered_modules, uses_grh)`.
    """
    visited: set[str] = set()
    ordered: list[str] = []
    uses_grh = False

    def dfs(mod: str) -> None:
        nonlocal uses_grh
        if mod in visited:
            return
        visited.add(mod)
        src = _module_to_lean_path(lean_dir, mod)
        if src.is_file():
            for imp in _parse_imports(src):
                if _GRH_IMPORT_RE.match(imp):
                    uses_grh = True
                if _is_baseline_module(imp):
                    continue
                if _module_to_lean_path(lean_dir, imp).is_file() or _module_to_olean_path(lean_dir, imp).is_file():
                    dfs(imp)
        ordered.append(mod)

    dfs(entry_module)
    return ordered, uses_grh


def _compute_baseline_identity(lean_dir: Path, search_paths: list[Path], baseline_mods: list[str]) -> str:
    h = hashlib.sha256()
    for name in ("lean-toolchain", "lake-manifest.json", "lakefile.toml", "lakefile.lean"):
        p = lean_dir / name
        if p.is_file():
            h.update(name.encode("utf-8") + b"\0" + p.read_bytes())
    for mod in baseline_mods:
        h.update(b"mod:" + mod.encode("utf-8") + b"\0")
    for sp in search_paths:
        try:
            rel = sp.relative_to(lean_dir).as_posix()
        except ValueError:
            rel = sp.as_posix()
        h.update(rel.encode("utf-8") + b"\0")
    return h.hexdigest()


def build_prepared_manifest(
    lean_dir: Path,
    entry_module: str,
    *,
    extra_modules: list[str] | None = None,
) -> tuple[dict[str, Any], list[Path], list[str]] | None:
    """Build a CI-parity `prepared.json` manifest when Goldbach baseline `.olean`s exist.

    Returns `(manifest_dict, lean_path_dirs, missing_olean_modules)` or `None` if this
    workspace is not a Goldbach-style Mathlib+ResearchSupport project.
    """
    olean_dirs = discover_lake_olean_dirs(lean_dir)
    has_mathlib = any((d / "Mathlib.olean").is_file() for d in olean_dirs)
    has_defs = any((d / "ResearchSupport" / "Defs.olean").is_file() for d in olean_dirs)
    if not (has_mathlib and has_defs):
        return None

    closure, uses_grh = collect_local_module_closure(lean_dir, entry_module)
    all_mods = list(dict.fromkeys([*closure, *(extra_modules or []), entry_module]))

    prepared_modules: list[dict[str, Any]] = []
    missing: list[str] = []
    for mod in all_mods:
        if _is_baseline_module(mod):
            continue
        olean = _module_to_olean_path(lean_dir, mod)
        if not olean.is_file():
            missing.append(mod)
            continue
        parts = [olean]
        srv = Path(str(olean) + ".server")
        priv = Path(str(olean) + ".private")
        if srv.is_file() and priv.is_file():
            parts.extend([srv, priv])
        prepared_modules.append(
            {
                "name": mod,
                "path": str(olean),
                "sha256": [_sha256_file(p) for p in parts],
            }
        )

    baseline_mods = ["Mathlib", "ResearchSupport.Defs"]
    if uses_grh:
        if any((d / "Main.olean").is_file() for d in olean_dirs):
            baseline_mods.append("Main")
        if any((d / "Statements.olean").is_file() for d in olean_dirs):
            baseline_mods.append("Statements")

    manifest: dict[str, Any] = {
        "targets": [entry_module],
        "modules": prepared_modules,
        "baseline": {
            "modules": baseline_mods,
            "identity": _compute_baseline_identity(lean_dir, olean_dirs, baseline_mods),
            "search_path": [str(d) for d in olean_dirs],
        },
    }
    return manifest, olean_dirs, missing


def _parse_json_tail(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    for idx in range(len(text) - 1, -1, -1):
        if text[idx] == "{":
            try:
                parsed = json.loads(text[idx:])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
    return None


def _fetch_live_statement(gap_id: str, *, kind: str = "prove", problem: str = "goldbach") -> str | None:
    prob = infer_problem_for_gap(gap_id, problem)
    if kind == "refute":
        prep = desk("prepare-task", {"gap": gap_id, "kind": "refute"}, problem=prob)
        gap = prep.get("gap") if isinstance(prep, dict) else None
        return gap.get("statement") if isinstance(gap, dict) else None
    prefix = "" if prob == "goldbach" else f"/problems/{prob}"
    url = f"{SITE}{prefix}/api/desk/task?{urllib.parse.urlencode({'gap': gap_id})}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        gap = data.get("gap") if isinstance(data, dict) else None
        return gap.get("statement") if isinstance(gap, dict) else None
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None


def _run_lake_build(lean_dir: Path, module: str, *, quiet: bool = False) -> None:
    if not quiet:
        print(f"[leck] Running `lake build {module}` in {lean_dir} ...", file=sys.stderr)
    proc = subprocess.run(
        ["lake", "build", module],
        cwd=str(lean_dir),
        capture_output=quiet,
        text=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-2000:] if quiet else ""
        raise SystemExit(f"`lake build {module}` failed with exit code {proc.returncode}." + (f"\n{detail}" if detail else ""))


def run_leck_preflight(
    *,
    lean_dir: Path,
    module: str,
    theorem: str | None = None,
    expected_statement: str | None = None,
    kind: str = "prove",
    context: str | None = None,
    jobs: int = 1,
    threads: int = 1,
    fresh: bool = True,
    no_build: bool = False,
    leck_version: str | None = None,
    leck_bin: str | Path | None = None,
    artifact_dir: Path | None = None,
    extra_modules: list[str] | None = None,
    expected_source_files: dict[str, bytes] | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    """Execute `leck` locally against `module` inside `lean_dir` and enforce Goldbach rules."""
    lean_dir = lean_dir.expanduser().resolve()
    if not (lean_dir / "lakefile.toml").is_file() and not (lean_dir / "lakefile.lean").is_file():
        raise SystemExit(f"Not a Lean Lake project (missing lakefile.toml / lakefile.lean): {lean_dir}")

    # Guard against stale .olean mismatch when checking an archive against a Lake checkout
    if expected_source_files:
        mismatches: list[str] = []
        for rel, expected_bytes in expected_source_files.items():
            sub_rel = rel.removeprefix("lean/")
            disk_file = lean_dir / sub_rel
            if not disk_file.is_file():
                mismatches.append(f"{rel} (missing in {lean_dir})")
            elif disk_file.read_bytes() != expected_bytes:
                mismatches.append(f"{rel} (differs from {disk_file})")
        if mismatches:
            raise SystemExit(
                "Source files in archive do not match the Lake workspace (--project) on disk; "
                "cannot trust workspace .olean files:\n  - " + "\n  - ".join(mismatches[:10])
            )

    leck_exe, worker_exe, resolved_ver = ensure_leck_binary(
        version=leck_version,
        leck_bin=leck_bin,
        quiet=quiet,
    )
    store_dir = (artifact_dir.expanduser().resolve() if artifact_dir else default_leck_cache_root() / "store")
    store_dir.mkdir(parents=True, exist_ok=True)

    thm_name = theorem or module
    prepared_bundle = build_prepared_manifest(lean_dir, module, extra_modules=extra_modules)

    # If Goldbach baseline is present and any submission/dep .olean is missing, build first unless --no-build
    if prepared_bundle is not None:
        _, _, missing = prepared_bundle
        if missing:
            if no_build:
                raise SystemExit(
                    f"Missing compiled .olean for: {', '.join(missing[:10])}. "
                    f"Run `lake build {module}` in {lean_dir} or omit --no-build."
                )
            _run_lake_build(lean_dir, module, quiet=quiet)
            prepared_bundle = build_prepared_manifest(lean_dir, module, extra_modules=extra_modules)
            assert prepared_bundle is not None
            _, _, missing_after = prepared_bundle
            if missing_after:
                raise SystemExit(f"Still missing compiled .olean after `lake build {module}`: {', '.join(missing_after[:10])}")

    env = dict(os.environ)
    env["LECK_WORKER"] = str(worker_exe)
    env.setdefault("RUST_MIN_STACK", str(128 * 1024 * 1024))
    bin_dir = str(leck_exe.parent)
    cur_path = env.get("PATH", "")
    if bin_dir not in cur_path.split(os.pathsep):
        env["PATH"] = os.pathsep.join([bin_dir, cur_path]) if cur_path else bin_dir

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="goldbach-leck-") as tmp:
        tmp_path = Path(tmp)
        cmd: list[str] = [str(leck_exe)]

        if expected_statement is not None:
            effective_stmt = f"¬ ({expected_statement})" if kind == "refute" else expected_statement
            expect_file = tmp_path / "expected_statement.txt"
            expect_file.write_text(effective_stmt, encoding="utf-8")
            mode = "match"
            cmd.append("match")
        else:
            expect_file = None
            mode = "inspect"
            cmd.append("inspect")

        if prepared_bundle is not None:
            manifest, olean_dirs, _ = prepared_bundle
            prepared_file = tmp_path / "prepared.json"
            prepared_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            env["LEAN_PATH"] = os.pathsep.join(str(d) for d in olean_dirs)
            cmd.extend(["--prepared", str(prepared_file)])
        else:
            cmd.append(f"+{module}")
            if no_build:
                cmd.append("--no-build")

        cmd.extend(["--theorem", thm_name])
        if expect_file is not None:
            cmd.extend(["--expect", str(expect_file)])
            if context and prepared_bundle is None:
                cmd.extend(["--context", context if context.startswith("+") else f"+{context}"])
        cmd.extend(["--artifact-dir", str(store_dir)])
        if fresh:
            cmd.append("--fresh")
        cmd.extend(["-j", str(max(1, int(jobs))), "-t", str(max(1, int(threads))), "--json"])

        if not quiet:
            print(
                f"[leck] Running kernel {mode} for {thm_name} (j={jobs}, t={threads}, fresh={fresh}) ...",
                file=sys.stderr,
            )
        proc = subprocess.run(
            cmd,
            cwd=str(lean_dir),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    elapsed_s = round(time.monotonic() - t0, 3)
    report = _parse_json_tail(proc.stdout)
    if report is None:
        diag = (proc.stderr or proc.stdout or f"leck exited with code {proc.returncode}").strip()[-2000:]
        return {
            "ok": False,
            "verdict": "ERROR" if proc.returncode != 1 else "REJECTED",
            "mode": mode,
            "module": module,
            "theorem": thm_name,
            "leck_version": resolved_ver,
            "leck_bin": str(leck_exe),
            "elapsed_s": elapsed_s,
            "returncode": proc.returncode,
            "diagnostic": diag,
        }

    module_outcome = report.get("module_outcome")
    matches_goal = report.get("matches_goal") if mode == "match" else None
    axioms = sorted(str(a) for a in (report.get("axioms") or []))
    forbidden_axioms = [a for a in axioms if a not in ALLOWED_AXIOMS]

    ok = module_outcome == "verified" and not forbidden_axioms and (mode != "match" or bool(matches_goal))
    diagnostic = ""
    if not ok:
        if forbidden_axioms:
            diagnostic = f"forbidden axioms used: {', '.join(forbidden_axioms)}"
        else:
            mod_reasons = [
                f"{m.get('module')}: {m.get('reason') or m.get('code')}"
                for m in (report.get("modules") or [])
                if isinstance(m, dict) and m.get("outcome") != "verified"
            ]
            diagnostic = str(
                report.get("reason")
                or report.get("message")
                or ("; ".join(mod_reasons) if mod_reasons else report.get("code") or "verification failed")
            )

    return {
        "ok": ok,
        "verdict": "ACCEPTED" if ok else "REJECTED",
        "mode": mode,
        "module": module,
        "theorem": thm_name,
        "module_outcome": module_outcome,
        "matches_goal": matches_goal,
        "code": report.get("code"),
        "axioms": axioms,
        "forbidden_axioms": forbidden_axioms,
        "elapsed_s": elapsed_s,
        "leck_version": resolved_ver,
        "leck_bin": str(leck_exe),
        "prepared_mode": prepared_bundle is not None,
        "diagnostic": diagnostic,
    }


def _resolve_target_to_module(target: str, lean_dir: Path | None) -> tuple[str, Path | None]:
    """Accept a Lean module (`Conjectures.X`), `+Module`, or `.lean` file path."""
    cleaned = target.strip()
    if cleaned.startswith("+"):
        return cleaned[1:], lean_dir
    p = Path(cleaned)
    if p.suffix == ".lean" or p.is_file():
        abs_p = p.expanduser().resolve()
        detected = lean_dir.expanduser().resolve() if lean_dir else find_lean_project(abs_p)
        if detected is None:
            raise SystemExit(f"Could not locate Lake project (lakefile.toml) for {abs_p}; pass --project <lean_dir>.")
        try:
            rel = abs_p.relative_to(detected)
        except ValueError:
            raise SystemExit(f"File {abs_p} is outside Lean project {detected}.") from None
        mod = ".".join(rel.with_suffix("").parts)
        return mod, detected
    return cleaned, lean_dir


def leck_command(args: Any) -> int:
    """Handle `goldbach_cli.py leck {install,check}` subcommands."""
    if args.leck_action == "install":
        leck_exe, worker_exe, ver = ensure_leck_binary(
            version=args.version,
            force=args.force,
            leck_bin=args.leck_bin,
        )
        ver_proc = subprocess.run(
            [str(leck_exe), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        out = {
            "installed": True,
            "version": ver,
            "leck_bin": str(leck_exe),
            "leck_worker_bin": str(worker_exe),
            "cli_version": (ver_proc.stdout or ver_proc.stderr).strip(),
        }
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.leck_action == "check":
        from .archive_submit import detect_entry, infer_gap_id, read_proof_source, validate_bundle

        target_str: str = args.target
        target_path = Path(target_str)
        expected_files: dict[str, bytes] | None = None
        extra_mods: list[str] | None = None

        if target_path.exists() and (
            target_path.is_dir() or target_path.name.lower().endswith((".tar.gz", ".tgz", ".zip"))
        ):
            files = read_proof_source(target_path)
            entry = detect_entry(files, args.entry_file)
            validate_bundle(files, entry)
            module = entry.removeprefix("lean/").removesuffix(".lean").replace("/", ".")
            extra_mods = [p.removeprefix("lean/").removesuffix(".lean").replace("/", ".") for p in files]
            expected_files = files
            lean_dir = Path(args.project) if args.project else find_lean_project(target_path)
        else:
            module, lean_dir = _resolve_target_to_module(target_str, Path(args.project) if args.project else None)
            if lean_dir is None:
                lean_dir = find_lean_project()

        if lean_dir is None:
            raise SystemExit(
                "Could not auto-detect a Lean Lake project (lakefile.toml / lakefile.lean). "
                "Pass --project <path/to/lean>."
            )

        if expected_files is None:
            from .lean_guard import FORBIDDEN_DECIDE_RE, check_source_guards

            src_path = _module_to_lean_path(lean_dir, module)
            if src_path.is_file():
                raw_src = src_path.read_bytes()
                try:
                    text_src = raw_src.decode("utf-8")
                except UnicodeDecodeError:
                    raise SystemExit(f"REFUSED: {src_path} is not valid UTF-8 text.") from None
                guard_errors = check_source_guards(
                    text_src,
                    len(raw_src),
                    label=src_path.name,
                    forbidden_re=FORBIDDEN_DECIDE_RE,
                )
                if guard_errors:
                    raise SystemExit("Preflight check failed:\n  - " + "\n  - ".join(guard_errors))

        expected_statement: str | None = None
        if args.expect:
            expected_statement = Path(args.expect).expanduser().read_text(encoding="utf-8").strip()
        elif not args.no_expect:
            gap_id = args.gap or (infer_gap_id(module, args.problem) if args.kind == "prove" else None)
            if gap_id:
                expected_statement = _fetch_live_statement(gap_id, kind=args.kind, problem=args.problem)
                if expected_statement is None:
                    print(
                        f"[leck] Warning: could not fetch live frozen statement for {gap_id}; falling back to `leck inspect`.",
                        file=sys.stderr,
                    )

        res = run_leck_preflight(
            lean_dir=lean_dir,
            module=module,
            theorem=args.theorem or module,
            expected_statement=expected_statement,
            kind=args.kind,
            context=args.context,
            jobs=args.jobs,
            threads=args.threads,
            fresh=not args.reuse_target,
            no_build=args.no_build,
            leck_version=args.leck_version,
            leck_bin=args.leck_bin,
            artifact_dir=Path(args.artifact_dir) if args.artifact_dir else None,
            extra_modules=extra_mods,
            expected_source_files=expected_files,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    raise SystemExit(f"Unknown leck subcommand: {args.leck_action}")
