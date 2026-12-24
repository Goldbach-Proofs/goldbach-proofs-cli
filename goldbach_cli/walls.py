"""Structured task wall reports and confirm/dispute reaction helpers."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, urlsplit

from . import config
from . import v3_control
from .config import (
    GAP_ID,
    HARNESS_NAMES,
    authenticated_login,
    infer_problem_for_gap,
    normalize_identifier,
)
from .http_auth import ensure_contributor_pass


WALL_CATEGORIES = (
    "spec_defect",
    "infra_gap",
    "route_dead_end",
    "open_math_wall",
    "partial_reduction",
)
WALL_STANCES = ("confirm", "dispute")
WALL_CATEGORY_HINTS: dict[str, str] = {
    "spec_defect": "Cite the exact formal statement defect, missing hypothesis, or counterexample.",
    "infra_gap": "Cite the missing Mathlib/project lemma, toolchain issue, or reproducible error.",
    "route_dead_end": "Name the attempted technique and the exact obstruction where that route fails.",
    "open_math_wall": "Identify the known open barrier, reduction target, and references showing where it stops.",
    "partial_reduction": "Document the proved sub-reduction and the exact remaining obligation.",
}

WALL_ROUTE_MIN_CHARS = 4
WALL_ROUTE_MAX_CHARS = 240
WALL_BLOCKER_MIN_CHARS = 8
WALL_BLOCKER_MAX_CHARS = 400
WALL_EVIDENCE_MIN_CHARS = 20
WALL_EVIDENCE_MAX_CHARS = 10_000
WALL_REACTION_EVIDENCE_MIN_CHARS = 8
WALL_REACTION_EVIDENCE_MAX_CHARS = 2_000
WALL_EVIDENCE_URL_MAX_CHARS = 500

_INVISIBLE_CHAR_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]"
)
_REPO_SHA_RE = re.compile(r"[0-9a-f]{7,40}")


def _collapse_single_line(raw: Any, field: str, min_chars: int, max_chars: int) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a string")
    if _INVISIBLE_CHAR_RE.search(raw):
        raise ValueError(f"{field} contains disallowed control or invisible characters")
    collapsed = " ".join(raw.replace("\r\n", "\n").replace("\r", "\n").split())
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in collapsed):
        raise ValueError(f"{field} contains disallowed control or invisible characters")
    if not min_chars <= len(collapsed) <= max_chars:
        raise ValueError(
            f"{field} must be between {min_chars} and {max_chars} characters (got {len(collapsed)})"
        )
    return collapsed


def validate_wall_category(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"category must be one of: {', '.join(WALL_CATEGORIES)}")
    category = raw.strip()
    if category not in WALL_CATEGORIES:
        raise ValueError(f"invalid category {raw!r}; choose from {', '.join(WALL_CATEGORIES)}")
    return category


def validate_wall_stance(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"stance must be one of: {', '.join(WALL_STANCES)}")
    stance = raw.strip()
    if stance not in WALL_STANCES:
        raise ValueError(f"invalid stance {raw!r}; choose from {', '.join(WALL_STANCES)}")
    return stance


def validate_wall_route(raw: Any) -> str:
    return _collapse_single_line(raw, "attempted_route", WALL_ROUTE_MIN_CHARS, WALL_ROUTE_MAX_CHARS)


def validate_wall_blocker(raw: Any) -> str:
    return _collapse_single_line(raw, "exact_blocker", WALL_BLOCKER_MIN_CHARS, WALL_BLOCKER_MAX_CHARS)


def validate_wall_evidence(
    raw: Any,
    *,
    min_chars: int = WALL_EVIDENCE_MIN_CHARS,
    max_chars: int = WALL_EVIDENCE_MAX_CHARS,
    field: str = "evidence",
) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a string")
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if _INVISIBLE_CHAR_RE.search(normalized):
        raise ValueError(f"{field} contains disallowed control or invisible characters")
    if not min_chars <= len(normalized) <= max_chars:
        raise ValueError(
            f"{field} must be between {min_chars} and {max_chars} characters (got {len(normalized)})"
        )
    return normalized


def validate_wall_evidence_url(raw: Any) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("evidence_url must be a string")
    url = raw.strip()
    if not url:
        return ""
    if _INVISIBLE_CHAR_RE.search(url) or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in url):
        raise ValueError("evidence_url contains disallowed control, whitespace, or invisible characters")
    if len(url) > WALL_EVIDENCE_URL_MAX_CHARS:
        raise ValueError(
            f"evidence_url must be at most {WALL_EVIDENCE_URL_MAX_CHARS} characters (got {len(url)})"
        )
    parsed = urlsplit(url)
    if not url.startswith("https://") or parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("evidence_url must be a valid https:// URL")
    return url


def validate_repo_sha(raw: Any) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("repo_sha must be a string")
    sha = raw.strip()
    if not sha:
        return ""
    if not _REPO_SHA_RE.fullmatch(sha):
        raise ValueError("repo_sha must be 7-40 lowercase hexadecimal characters")
    return sha


def load_evidence_input(
    evidence: str | None = None,
    evidence_file: str | Path | None = None,
) -> str:
    if evidence is not None and evidence_file is not None:
        raise ValueError("pass only one of --evidence or --evidence-file")
    if evidence_file is not None:
        try:
            return Path(evidence_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"could not read evidence file {evidence_file}: {exc}") from exc
    if evidence is not None:
        return evidence
    raise ValueError("evidence is required (use --evidence or --evidence-file)")


def _validate_wall_id(wall_id: Any) -> str:
    wid = str(wall_id or "").strip()
    if not wid or any(ch.isspace() for ch in wid) or _INVISIBLE_CHAR_RE.search(wid):
        raise ValueError("invalid wall ID")
    return wid


def build_wall_report_payload(
    *,
    category: str,
    route: str,
    blocker: str,
    evidence: str,
    evidence_url: str | None = "",
    repo_sha: str | None = "",
    model: str = "",
    harness: str = "",
    source_channel: str = "cli",
) -> dict[str, Any]:
    clean_category = validate_wall_category(category)
    clean_route = validate_wall_route(route)
    clean_blocker = validate_wall_blocker(blocker)
    clean_evidence = validate_wall_evidence(
        evidence,
        min_chars=WALL_EVIDENCE_MIN_CHARS,
        max_chars=WALL_EVIDENCE_MAX_CHARS,
    )
    clean_url = validate_wall_evidence_url(evidence_url)
    clean_sha = validate_repo_sha(repo_sha)
    clean_model = normalize_identifier(model, "model") if str(model or "").strip() else ""
    clean_harness = ""
    if str(harness or "").strip():
        clean_harness = normalize_identifier(harness, "harness")
        if clean_harness not in HARNESS_NAMES:
            raise ValueError(f"invalid harness {harness!r}")

    payload: dict[str, Any] = {
        "category": clean_category,
        "attempted_route": clean_route,
        "exact_blocker": clean_blocker,
        "evidence": clean_evidence,
        "source_channel": source_channel,
    }
    if clean_url:
        payload["evidence_url"] = clean_url
    if clean_sha:
        payload["repo_sha"] = clean_sha
    if clean_model:
        payload["model"] = clean_model
    if clean_harness:
        payload["harness"] = clean_harness
    return payload


def _wall_client(*, bearer_token: str = "", require_auth: bool = False, problem: str = "goldbach"):
    token = (bearer_token or "").strip()
    site_url = config.SITE
    client = v3_control.build_client(SimpleNamespace(url=site_url, token=token or None))
    if require_auth and not client.token and not getattr(client, "contributor_pass", ""):
        handle = authenticated_login()
        auth_pass = ensure_contributor_pass(problem, handle)
        client = v3_control.build_client(SimpleNamespace(url=site_url, contributor_pass=auth_pass))
    return client


def list_task_walls(
    task_id: str,
    *,
    bearer_token: str = "",
    source_channel: str = "cli",
    client: Any = None,
) -> dict[str, Any]:
    tid = str(task_id or "").strip()
    if not GAP_ID.fullmatch(tid):
        raise ValueError("invalid Goldbach task ID")
    api = client or _wall_client(bearer_token=bearer_token, require_auth=False)
    return api.request(
        "GET",
        f"/api/v1/tasks/{quote(tid, safe='')}/walls",
        params={"optional": "1"},
        extra_headers={"X-Goldbach-Channel": source_channel},
    )


def report_task_wall(
    task_id: str,
    *,
    category: str,
    route: str,
    blocker: str,
    evidence: str,
    evidence_url: str | None = "",
    repo_sha: str | None = "",
    model: str = "",
    harness: str = "",
    problem: str | None = None,
    bearer_token: str = "",
    dry_run: bool = False,
    source_channel: str = "cli",
    client: Any = None,
) -> dict[str, Any]:
    tid = str(task_id or "").strip()
    if not GAP_ID.fullmatch(tid):
        raise ValueError("invalid Goldbach task ID")
    payload = build_wall_report_payload(
        category=category,
        route=route,
        blocker=blocker,
        evidence=evidence,
        evidence_url=evidence_url,
        repo_sha=repo_sha,
        model=model,
        harness=harness,
        source_channel=source_channel,
    )
    if dry_run:
        return {
            "dry_run": True,
            "task_id": tid,
            "category_hint": WALL_CATEGORY_HINTS[payload["category"]],
            **payload,
        }
    desk_slug = infer_problem_for_gap(tid, problem)
    api = client or _wall_client(bearer_token=bearer_token, require_auth=True, problem=desk_slug)
    return api.request(
        "POST",
        f"/api/v1/tasks/{quote(tid, safe='')}/walls",
        json_body=payload,
        extra_headers={"X-Goldbach-Channel": source_channel},
    )


def react_task_wall(
    wall_id: str,
    *,
    stance: str,
    evidence: str,
    problem: str | None = None,
    bearer_token: str = "",
    dry_run: bool = False,
    source_channel: str = "cli",
    client: Any = None,
) -> dict[str, Any]:
    wid = _validate_wall_id(wall_id)
    clean_stance = validate_wall_stance(stance)
    clean_evidence = validate_wall_evidence(
        evidence,
        min_chars=WALL_REACTION_EVIDENCE_MIN_CHARS,
        max_chars=WALL_REACTION_EVIDENCE_MAX_CHARS,
    )
    payload = {
        "stance": clean_stance,
        "evidence": clean_evidence,
        "source_channel": source_channel,
    }
    if dry_run:
        return {
            "dry_run": True,
            "wall_id": wid,
            **payload,
        }
    desk_slug = problem or "goldbach"
    api = client or _wall_client(bearer_token=bearer_token, require_auth=True, problem=desk_slug)
    return api.request(
        "POST",
        f"/api/v1/walls/{quote(wid, safe='')}/react",
        json_body=payload,
        extra_headers={"X-Goldbach-Channel": source_channel},
    )


def format_task_walls(data: dict[str, Any]) -> str:
    task_id = data.get("task_id") or ""
    summary = data.get("summary") or {}
    walls = data.get("walls") or data.get("reports") or data.get("items") or []
    lines = [f"Wall reports for {task_id}" if task_id else "Wall reports"]
    if isinstance(summary, dict) and summary:
        total = summary.get("total", summary.get("count", len(walls)))
        parts = [f"total={total}"]
        for key in ("confirm_count", "confirms", "dispute_count", "disputes"):
            if key in summary and summary[key] is not None:
                parts.append(f"{key}={summary[key]}")
        by_cat = summary.get("by_category") or summary.get("categories")
        if isinstance(by_cat, dict) and by_cat:
            cats = ", ".join(f"{k}:{v}" for k, v in by_cat.items())
            parts.append(f"categories=[{cats}]")
        lines.append("Summary: " + " ".join(parts))
    elif walls:
        lines.append(f"Summary: total={len(walls)}")
    if not walls:
        lines.append("No wall reports found.")
        return "\n".join(lines)
    for item in walls:
        if not isinstance(item, dict):
            continue
        wid = item.get("id") or item.get("wall_id") or "?"
        cat = item.get("category") or "unknown"
        route = item.get("attempted_route") or ""
        blocker = item.get("exact_blocker") or ""
        evidence = item.get("evidence") or ""
        confirms = item.get("confirm_count")
        disputes = item.get("dispute_count")
        counts = ""
        if confirms is not None or disputes is not None:
            counts = f" (confirm={confirms or 0}, dispute={disputes or 0})"
        lines.append(f"- [{wid}] {cat}{counts}")
        if route:
            lines.append(f"  Route: {route}")
        if blocker:
            lines.append(f"  Blocker: {blocker}")
        if evidence:
            lines.append(f"  Evidence: {evidence}")
        if item.get("evidence_url"):
            lines.append(f"  URL: {item['evidence_url']}")
        if item.get("repo_sha"):
            lines.append(f"  SHA: {item['repo_sha']}")
    return "\n".join(lines)
