"""Read-only CLI discovery and explicit skill export for other workspaces."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from . import __version__
from .config import SITE, cli_command, site_name
from .v3_control import ApiError, Client, build_client


SKILLS = {
    "goldbach-cli": "Solve, check and submit a proof or refutation / 选题、证明、预检、提交与查回执",
    "goldbach-desk-launch": "Validate and launch a research desk / 新建研究台、路线及首批题目",
    "goldbach-research-loop": "Decompose a problem, review tasks and reuse results / 拆题、复核、发布与回接",
}


def skills_root() -> Path:
    package_dir = Path(__file__).resolve().parent
    bundled = package_dir / "bundled_skills"
    if bundled.is_dir():
        return bundled
    return package_dir.parent / ".agents" / "skills"


def _export_filter(source: Path):
    """Limit source-tree exports to the same resources we package in wheels."""
    suffixes = {"scripts": ".py", "examples": ".json", "references": ".md",
                "references/exemplars": ".md"}

    def ignore(folder, names):
        relative = Path(folder).relative_to(source).as_posix()
        skipped = []
        for name in names:
            item = Path(folder) / name
            if name.startswith(".") or item.is_symlink():
                skipped.append(name)
            elif item.is_dir():
                if item.relative_to(source).as_posix() not in suffixes:
                    skipped.append(name)
            elif not ((relative == "." and name == "SKILL.md") or item.suffix == suffixes.get(relative)):
                skipped.append(name)
        return skipped

    return ignore


def skills_command(args):
    root = skills_root()
    if args.operation == "list":
        rows = [
            {"name": name, "purpose": purpose, "path": str(root / name / "SKILL.md"),
             "available": (root / name / "SKILL.md").is_file()}
            for name, purpose in SKILLS.items()
        ]
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for row in rows:
                print(f"{row['name']}  {row['purpose']}\n  {row['path']}")
        return

    source = root / args.name
    if source.is_symlink() or (source / "SKILL.md").is_symlink() or not (source / "SKILL.md").is_file():
        raise SystemExit(f"Missing bundled skill {args.name}. Update or reinstall goldbach-proofs-cli.")
    if args.operation == "show":
        print((source / "SKILL.md").read_text(encoding="utf-8"), end="")
        return

    # Resolve both sides so Windows short paths and other aliases compare equally.
    source = source.resolve()
    destination = args.dest.expanduser().resolve() / args.name
    if destination.is_relative_to(source):
        raise SystemExit("Select a skills directory outside the bundled skill.")
    try:
        shutil.copytree(source, destination, ignore=_export_filter(source))
    except FileExistsError:
        raise SystemExit(f"{destination} already exists. Keep local edits and choose another --dest.") from None
    except OSError as exc:
        raise SystemExit(f"Could not copy {args.name} to {destination}: {exc}") from None
    print(f"Installed {destination / 'SKILL.md'}. Reload your agent's skills or start a new session.")


def doctor(args):
    """Offer next actions without running gh, invoking a toolchain or calling a server."""
    root = Path.cwd()
    from types import SimpleNamespace
    v3_url = build_client(SimpleNamespace(), warn=False).base_url
    reader = build_client(SimpleNamespace(url=SITE), warn=False)
    has_bearer = bool(reader.token)
    has_pass = bool(reader.contributor_pass)
    proof_root = (root / "research" / "gaps.json").is_file() or (root / "research" / "problems.json").is_file()
    tools = {tool: shutil.which(tool) is not None for tool in ("git", "gh", "lean", "lake")}
    skill_files = {name: (skills_root() / name / "SKILL.md").is_file() for name in SKILLS}
    hints = []
    if SITE != v3_url:
        hints.append("Desk and v3 sites differ. Check GOLDBACH_SITE and GB_URL before continuing.")
    if not tools["gh"]:
        hints.append("Install GitHub CLI (gh) for contributor authorization and Git submissions.")
    if not has_pass and not has_bearer:
        hints.append(f"To list tasks, sign in with gh and run {cli_command('auth')}.")
    else:
        hints.append(f"To check task access, run {cli_command('tasks', '--compact', '--limit', '3')}.")
    if not proof_root:
        hints.append("Use a proof checkout root for claim or Git submit. prepare and submit PATH work here.")
    if not all(skill_files.values()):
        hints.append("Bundled skills are missing. Update or reinstall goldbach-proofs-cli.")
    info = {
        "version": __version__, "python": sys.version.split()[0], "launcher": cli_command(),
        "desk_site": site_name(SITE), "v3_site": site_name(v3_url),
        "tools_found": tools, "proof_checkout": proof_root,
        "local_credentials_unverified": {"contributor_pass": has_pass, "v3_token_for_desk": has_bearer},
        "bundled_skills": skill_files, "next_steps": hints,
    }
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(f"Goldbach CLI {__version__} | Python {info['python']} | {info['launcher']}")
        print(f"Desk {info['desk_site']} | v3 {info['v3_site']} | proof checkout {proof_root}")
        for label in ("tools_found", "local_credentials_unverified", "bundled_skills"):
            print(label.replace("_", " ") + "  " + "  ".join(
                f"{key}={'yes' if found else 'no'}" for key, found in info[label].items()
            ))
        for hint in hints:
            print(f"- {hint}")


def search_imports(args):
    """Search the public ETag-cached module index. Names alone do not establish hypotheses."""
    needle = args.query.strip().casefold()
    if not needle or not 1 <= args.limit <= 200:
        raise SystemExit("Give a non-empty search term and --limit between 1 and 200.")
    if args.offset < 0:
        raise SystemExit("--offset must be non-negative.")
    try:
        modules = Client(SITE).fetch_verified_imports()
    except (ApiError, ValueError, OSError) as exc:
        raise SystemExit(f"Could not read verified-imports.json: {exc}") from None
    matches = sorted(m for m in modules if needle in m.casefold())
    items = [{"module": m, "sha256": modules[m], "file": "lean/" + m.replace(".", "/") + ".lean"}
             for m in matches[args.offset:args.offset + args.limit]]
    if args.json:
        print(json.dumps({"total": len(matches), "modules": items}, ensure_ascii=False, indent=2))
    else:
        print(f"{len(matches)} matching modules, showing {len(items)}. Check signatures and task imports before reuse.")
        for item in items:
            print(f"{item['module']}  {item['file']}")


def register_commands(modes):
    check = modes.add_parser("doctor", help="show offline setup, site, credentials present and next steps")
    check.add_argument("--json", action="store_true")
    check.set_defaults(discover=doctor)

    skills = modes.add_parser("skills", help="find, read or copy the three bundled agent skills")
    actions = skills.add_subparsers(dest="operation", required=True)
    listing = actions.add_parser("list", help="show purposes and absolute paths")
    listing.add_argument("--json", action="store_true")
    show = actions.add_parser("show", help="print a skill entry point")
    install = actions.add_parser("install", help="copy one skill and its resources without overwriting")
    for sub in (show, install):
        sub.add_argument("name", choices=SKILLS)
    install.add_argument("--dest", type=Path, required=True, help="parent skills directory, e.g. ~/.agents/skills")
    skills.set_defaults(discover=skills_command)

    imports = modes.add_parser("imports", help="search verified-imports.json by module name")
    imports.add_argument("query", help="case-insensitive substring, e.g. GreenTao")
    imports.add_argument("--limit", type=int, default=20)
    imports.add_argument("--offset", type=int, default=0, help="number of matching modules to skip (default: 0)")
    imports.add_argument("--json", action="store_true")
    imports.set_defaults(discover=search_imports)
