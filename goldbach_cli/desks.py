"""Research desk validation, one-stop launch orchestration, and live verification helpers.

Zero external dependencies — shared by `goldbach_cli.v3_control` (`v3 desk ...`)
and `goldbach_cli.mcp_server` (`goldbach-mcp` / `goldbach_cli.py mcp`).
"""

from __future__ import annotations

import graphlib
import json
import re
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, urlsplit
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from .v3_control import ApiError, Client, INVISIBLE_CHAR_RE, UnixHTTPConnection

DESK_SLUG_RE = re.compile(r"^[a-z]+(?:-[a-z]+)*$")
ROUTE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
TASK_ID_RE = re.compile(r"^L-[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_DESK_SLUG_LENGTH = 32
MAX_DESK_MATERIALS = 16
DEFAULT_TASK_POINTS_BASE = 1
PUBLISH_MAX_TASK_POINTS_BASE = 500
MAX_TASK_POINTS_BASE = 100_000
RESERVED_DESK_SLUGS = frozenset({
    "goldbach",
    "verdicts",
    "cuts",
    "control-plane",
    "activity",
    "platform",
    "actor-moderation",
    "github-device",
    "contributor-links",
    "task-display",
    "page-views",
    "link-clicks",
    "fact-graph",
})


def _check_text(
    errors: list[str],
    value: Any,
    field: str,
    *,
    required: bool,
    max_len: int,
) -> str:
    text = str(value if value is not None else "").strip()
    if required and not text:
        errors.append(f"{field}: required non-empty string")
        return ""
    if len(text) > max_len:
        errors.append(f"{field}: exceeds {max_len} characters")
    if INVISIBLE_CHAR_RE.search(text):
        errors.append(f"{field}: contains forbidden control or invisible Unicode characters")
    return text


def _normalize_bilingual_input(spec: dict[str, Any], key: str, alias_key: str = "") -> tuple[str, str]:
    raw = spec.get(key)
    if isinstance(raw, dict):
        zh = raw.get("zh")
        en = raw.get("en")
    else:
        zh = spec.get(f"{key}_zh")
        en = spec.get(f"{key}_en")
    if (zh is None or zh == "") and alias_key:
        alt = spec.get(alias_key)
        if isinstance(alt, dict):
            zh = alt.get("zh")
        else:
            zh = spec.get(f"{alias_key}_zh")
    if (en is None or en == "") and alias_key:
        alt = spec.get(alias_key)
        if isinstance(alt, dict):
            en = alt.get("en")
        else:
            en = spec.get(f"{alias_key}_en")
    return str(zh or "").strip(), str(en or "").strip()


def validate_desk_spec_local(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate a desk launch specification locally before sending any network request.

    Accepts either flat fields (`title_zh`/`title_en`, `summary_zh`/`summary_en`, ...)
    or nested bilingual dicts (`title: {zh, en}`, `summary: {zh, en}`, ...).
    """
    errors: list[str] = []
    if not isinstance(spec, dict):
        return {"ok": False, "errors": ["spec must be a JSON object"], "normalized_desk": {}, "routes": [], "tasks": []}

    slug = str(spec.get("slug") or "").strip()
    if (
        not slug
        or len(slug) > MAX_DESK_SLUG_LENGTH
        or not DESK_SLUG_RE.fullmatch(slug)
        or slug in RESERVED_DESK_SLUGS
    ):
        errors.append(
            f"slug {slug!r}: must be 1..{MAX_DESK_SLUG_LENGTH} lowercase ASCII words separated by single hyphens "
            "and not a reserved slug"
        )

    title_zh_raw, title_en_raw = _normalize_bilingual_input(spec, "title")
    question_zh_raw, question_en_raw = _normalize_bilingual_input(spec, "question")
    summary_zh_raw, summary_en_raw = _normalize_bilingual_input(spec, "summary", alias_key="description")
    bg_zh_raw, bg_en_raw = _normalize_bilingual_input(spec, "background")

    title_zh = _check_text(errors, title_zh_raw, "title_zh", required=True, max_len=160)
    title_en = _check_text(errors, title_en_raw, "title_en", required=True, max_len=160)
    question_zh = _check_text(errors, question_zh_raw, "question_zh", required=True, max_len=500)
    question_en = _check_text(errors, question_en_raw, "question_en", required=True, max_len=500)
    summary_zh = _check_text(errors, summary_zh_raw, "summary_zh", required=True, max_len=4000)
    summary_en = _check_text(errors, summary_en_raw, "summary_en", required=True, max_len=4000)
    formula = _check_text(errors, spec.get("formula"), "formula", required=True, max_len=200)
    background_zh = _check_text(errors, bg_zh_raw, "background_zh", required=False, max_len=4000)
    background_en = _check_text(errors, bg_en_raw, "background_en", required=False, max_len=4000)

    visibility = str(spec.get("visibility") or "public").strip().lower()
    if visibility not in ("public", "reserve"):
        errors.append(f"visibility {visibility!r}: must be 'public' or 'reserve'")

    materials: list[dict[str, str]] = []
    raw_materials = spec.get("materials")
    if raw_materials is not None:
        if not isinstance(raw_materials, list):
            errors.append("materials: must be a list of {zh, en, url} objects")
        else:
            if len(raw_materials) > MAX_DESK_MATERIALS:
                errors.append(f"materials: exceeds max count {MAX_DESK_MATERIALS}")
            for idx, item in enumerate(raw_materials):
                if not isinstance(item, dict):
                    errors.append(f"materials[{idx}]: must be an object")
                    continue
                m_zh = _check_text(errors, item.get("zh"), f"materials[{idx}].zh", required=True, max_len=200)
                m_en = _check_text(errors, item.get("en"), f"materials[{idx}].en", required=True, max_len=200)
                m_url = str(item.get("url") or "").strip()
                try:
                    parsed_url = urlsplit(m_url)
                except ValueError:
                    parsed_url = None
                if (
                    not m_url
                    or len(m_url) > 500
                    or parsed_url is None
                    or parsed_url.scheme.lower() not in ("http", "https")
                    or not parsed_url.hostname
                    or any(ch.isspace() for ch in m_url)
                    or INVISIBLE_CHAR_RE.search(m_url)
                ):
                    errors.append(f"materials[{idx}].url: must be a valid http(s) URL")
                else:
                    materials.append({"zh": m_zh, "en": m_en, "url": m_url})

    if materials:
        background_zh = background_zh or summary_zh
        background_en = background_en or summary_en

    routes: list[dict[str, Any]] = []
    seen_route_ids: set[str] = set()
    raw_routes = spec.get("routes")
    if raw_routes is not None:
        if not isinstance(raw_routes, list):
            errors.append("routes: must be a list")
        else:
            if len(raw_routes) > 32:
                errors.append("routes: exceeds max count 32")
            for idx, ritem in enumerate(raw_routes):
                if not isinstance(ritem, dict):
                    errors.append(f"routes[{idx}]: must be an object")
                    continue
                rid = str(ritem.get("id") or "").strip()
                if not ROUTE_ID_RE.fullmatch(rid):
                    errors.append(f"routes[{idx}].id {rid!r}: invalid route id")
                elif rid in seen_route_ids:
                    errors.append(f"routes[{idx}].id {rid!r}: duplicate route id")
                else:
                    seen_route_ids.add(rid)
                rt_zh_raw, rt_en_raw = _normalize_bilingual_input(ritem, "title")
                rd_zh_raw, rd_en_raw = _normalize_bilingual_input(ritem, "description")
                rt_zh = _check_text(errors, rt_zh_raw, f"routes[{idx}].title_zh", required=True, max_len=160)
                rt_en = _check_text(errors, rt_en_raw, f"routes[{idx}].title_en", required=True, max_len=160)
                rd_zh = _check_text(errors, rd_zh_raw, f"routes[{idx}].description_zh", required=False, max_len=2000)
                rd_en = _check_text(errors, rd_en_raw, f"routes[{idx}].description_en", required=False, max_len=2000)
                feeds_raw = ritem.get("feeds") or []
                if not isinstance(feeds_raw, list) or not all(isinstance(f, str) for f in feeds_raw):
                    errors.append(f"routes[{idx}].feeds: must be a list of route IDs")
                    feeds: list[str] = []
                else:
                    feeds = list(dict.fromkeys(f.strip() for f in feeds_raw if f.strip()))
                routes.append({
                    "id": rid,
                    "title_zh": rt_zh,
                    "title_en": rt_en,
                    "description_zh": rd_zh,
                    "description_en": rd_en,
                    "feeds": feeds,
                })
            route_sorter: graphlib.TopologicalSorter[str] = graphlib.TopologicalSorter()
            for rt in routes:
                for target in rt["feeds"]:
                    if target == rt["id"] or target not in seen_route_ids:
                        errors.append(f"route {rt['id']!r}: invalid feed target {target!r}")
                route_sorter.add(rt["id"], *[t for t in rt["feeds"] if t != rt["id"] and t in seen_route_ids])
            try:
                route_sorter.prepare()
            except graphlib.CycleError:
                errors.append("routes: initial routes contain a dependency cycle")

    tasks: list[dict[str, Any]] = []
    seen_task_ids: set[str] = set()
    raw_tasks = spec.get("tasks")
    if raw_tasks is not None:
        if not isinstance(raw_tasks, list):
            errors.append("tasks: must be a list")
        else:
            if len(raw_tasks) > 64:
                errors.append("tasks: exceeds max batch size 64")
            prefix = f"L-{slug}-" if slug else "L-"
            for idx, titem in enumerate(raw_tasks):
                if not isinstance(titem, dict):
                    errors.append(f"tasks[{idx}]: must be an object")
                    continue
                tid = str(titem.get("id") or "").strip()
                if not tid or len(tid) > 80 or not TASK_ID_RE.fullmatch(tid):
                    errors.append(f"tasks[{idx}].id {tid!r}: invalid task id")
                elif slug and not tid.startswith(prefix):
                    errors.append(f"tasks[{idx}].id {tid!r}: must start with {prefix!r}")
                elif tid in seen_task_ids:
                    errors.append(f"tasks[{idx}].id {tid!r}: duplicate task id")
                else:
                    seen_task_ids.add(tid)
                stmt = str(titem.get("statement") or "").strip()
                if not stmt:
                    errors.append(f"tasks[{idx}].statement: required non-empty Lean proposition")
                elif len(stmt) > 8000:
                    errors.append(f"tasks[{idx}].statement: exceeds 8000 characters")
                elif INVISIBLE_CHAR_RE.search(stmt):
                    errors.append(f"tasks[{idx}].statement: contains forbidden invisible/control characters")
                t_route = str(titem.get("route_id") or titem.get("track") or "default").strip()
                if seen_route_ids and t_route != "default" and t_route not in seen_route_ids:
                    errors.append(f"tasks[{idx}].route_id {t_route!r}: not found in declared routes")
                t_vis = str(titem.get("visibility") or "public").strip().lower()
                if t_vis not in ("public", "reserve"):
                    errors.append(f"tasks[{idx}].visibility {t_vis!r}: must be 'public' or 'reserve'")
                if "points_base" in titem and titem["points_base"] is not None:
                    pb = titem["points_base"]
                    if isinstance(pb, bool) or not isinstance(pb, int) or pb < DEFAULT_TASK_POINTS_BASE or pb > MAX_TASK_POINTS_BASE:
                        errors.append(
                            f"tasks[{idx}].points_base {pb!r}: must be an integer between "
                            f"{DEFAULT_TASK_POINTS_BASE} and {MAX_TASK_POINTS_BASE}"
                        )
                tasks.append(dict(titem))

    normalized_desk: dict[str, Any] = {
        "slug": slug,
        "title_zh": title_zh,
        "title_en": title_en,
        "question_zh": question_zh,
        "question_en": question_en,
        "summary_zh": summary_zh,
        "summary_en": summary_en,
        "formula": formula,
        "background_zh": background_zh,
        "background_en": background_en,
        "materials": materials,
        "visibility": visibility,
    }
    if routes:
        normalized_desk["routes"] = routes

    return {
        "ok": not errors,
        "errors": errors,
        "normalized_desk": normalized_desk,
        "routes": routes,
        "tasks": tasks,
    }


def _http_probe(client: Client, path: str, *, timeout: float = 20.0) -> tuple[int, str, bytes]:
    """Perform a raw GET request through the Client's base_url or unix_socket."""
    import gzip as _gzip

    headers = {"User-Agent": "goldbach-proofs-cli-v3/2.9", "Accept-Encoding": "gzip"}
    if client.unix_socket:
        conn = UnixHTTPConnection(client.unix_socket, timeout=timeout)
        try:
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            if raw and (resp.getheader("Content-Encoding") or "").strip().lower() == "gzip":
                raw = _gzip.decompress(raw)
            return resp.status, (resp.getheader("Content-Type") or ""), raw
        finally:
            conn.close()
    url = client.base_url + path
    req = Request(url, headers=headers, method="GET")
    host = urlparse(url).hostname or ""
    opener = build_opener(ProxyHandler({})) if host in ("127.0.0.1", "localhost", "::1") else None
    try:
        resp_cm = opener.open(req, timeout=timeout) if opener is not None else urlopen(req, timeout=timeout)
        with resp_cm as resp:
            raw = resp.read()
            if raw and (resp.headers.get("Content-Encoding") or "").strip().lower() == "gzip":
                raw = _gzip.decompress(raw)
            return resp.status, (resp.headers.get("Content-Type") or ""), raw
    except HTTPError as exc:
        raw = exc.read()
        if raw and exc.headers and (exc.headers.get("Content-Encoding") or "").strip().lower() == "gzip":
            try:
                raw = _gzip.decompress(raw)
            except OSError:
                pass
        return exc.code, (exc.headers.get("Content-Type") or "" if exc.headers else ""), raw
    except URLError as exc:
        raise ApiError(0, "network_error", f"cannot reach {url}: {exc}")


def verify_desk_live(client: Client, slug: str) -> dict[str, Any]:
    """Verify a desk's API record and live HTML / API endpoints after launch."""
    desk = client.request("GET", f"/api/v1/desks/{slug}")
    visibility = str(desk.get("visibility") or "public")
    checks: dict[str, Any] = {
        "api_desk": {"ok": True, "visibility": visibility, "routes": len(desk.get("routes") or [])},
    }
    if visibility != "public":
        return {
            "ok": True,
            "slug": slug,
            "visibility": visibility,
            "note": "Desk is not public yet; skipped public HTML/API probes.",
            "checks": checks,
            "desk": desk,
        }

    base_path = "/" if slug == "goldbach" else f"/problems/{slug}/"
    all_ok = True
    for key, path, expect_html in (
        ("page_zh", f"{base_path}?lang=zh", True),
        ("page_en", f"{base_path}?lang=en", True),
        ("api_overview", f"{base_path}api/overview", False),
        ("api_tasks", f"{base_path}api/tasks?view=compact&limit=5", False),
    ):
        status, ctype, raw = _http_probe(client, path)
        ok = status == 200 and (
            ("text/html" in ctype.lower() and b"site.css" in raw)
            if expect_html
            else ("application/json" in ctype.lower())
        )
        entry: dict[str, Any] = {"ok": ok, "status": status, "content_type": ctype, "bytes": len(raw)}
        if expect_html and ok:
            text = raw.decode("utf-8", "replace")
            title_check = desk.get("title_zh") if key == "page_zh" else desk.get("title_en")
            entry["title_present"] = bool(title_check and title_check in text)
        if not ok:
            all_ok = False
        checks[key] = entry

    return {
        "ok": all_ok,
        "slug": slug,
        "visibility": visibility,
        "public_url": f"{client.base_url}{base_path}",
        "checks": checks,
        "desk": desk,
    }


def launch_desk_bundle(
    client: Client,
    spec: dict[str, Any],
    *,
    dry_run: bool = False,
    skip_lean_check: bool = False,
    wait_tasks: bool = False,
    poll_interval: float = 2.0,
    verify_live: bool = False,
) -> dict[str, Any]:
    """Validate and launch a new research desk (plus optional routes and initial tasks)."""
    local = validate_desk_spec_local(spec)
    if not local["ok"]:
        return {
            "ok": False,
            "dry_run": dry_run,
            "stage": "local_validation",
            "errors": local["errors"],
        }

    desk_payload = local["normalized_desk"]
    slug = desk_payload["slug"]
    tasks = local["tasks"]

    desk_res = client.request(
        "POST",
        "/api/v1/desks",
        params={"dry_run": "1"} if dry_run else None,
        json_body=desk_payload,
    )

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "slug": slug,
            "desk_preview": desk_res,
            "tasks_local_validated": len(tasks),
            "note": (
                "Server dry-run passed for desk & routes. Initial tasks passed local preflight "
                "(server Lean check runs once the desk is created)."
                if tasks
                else "Server dry-run passed for desk & routes."
            ),
        }

    tasks_res: dict[str, Any] | None = None
    job_res: dict[str, Any] | None = None
    if tasks:
        tasks_res = client.request(
            "POST",
            "/api/v1/tasks",
            params={"skip_lean_check": "1"} if skip_lean_check else None,
            json_body={"desk": slug, "tasks": tasks},
        )
        if wait_tasks and tasks_res.get("status") == "checking" and tasks_res.get("job_id"):
            jid = str(tasks_res["job_id"])
            while True:
                job_res = client.request("GET", f"/api/v1/jobs/{jid}")
                if job_res.get("state") in ("completed", "failed", "cancelled"):
                    break
                time.sleep(poll_interval)

    live_check: dict[str, Any] | None = None
    if verify_live and desk_res.get("visibility") == "public":
        live_check = verify_desk_live(client, slug)

    public_url = f"{client.base_url}/problems/{slug}/"
    out: dict[str, Any] = {
        "ok": True if live_check is None else bool(live_check.get("ok")),
        "dry_run": False,
        "slug": slug,
        "public_url": public_url,
        "desk": desk_res,
    }
    if tasks_res is not None:
        out["tasks_submission"] = tasks_res
    if job_res is not None:
        out["tasks_job"] = job_res
    if live_check is not None:
        out["live_check"] = live_check
    return out
