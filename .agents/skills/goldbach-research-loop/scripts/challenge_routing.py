"""Read-only challenge observations. Release approval is a separate, named review."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

import mols_release_gate as gate
from parent_target import routing_observation


CAPABILITIES = ("dynamic_creation", "mixed_discovery", "exclude_challenges", "auto_excluded",
                "shortlist_excluded", "explicit_id")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_contract(contract, base, desk, now):
    """Policy v3.2 alone doesn't identify the deployed build or its claim rules."""
    require(isinstance(contract, dict) and contract.get("base") == base and contract.get("desk") == desk
            and contract.get("cohort") == "dynamic" and gate.badge(
                contract, "deployment_ref", "attested_by", "policy_version", "contract_revision", "checked_at")
            and re.fullmatch("[a-f0-9]{40}", contract["contract_revision"]),
            "need a current deployment attestation for this site and dynamic desk")
    checked = gate.time_at(contract["checked_at"])
    require(checked <= now <= checked + gate.LIMIT, "stale or future deployment attestation")
    caps = contract.get("capabilities")
    require(not contract.keys() - {"base", "desk", "cohort", "deployment_ref", "attested_by", "policy_version",
                                   "contract_revision", "checked_at", "capabilities", "control"}
            and isinstance(caps, dict) and set(caps) == set(CAPABILITIES)
            and all(v is True for v in caps.values()),
            "incomplete challenge routing contract")
    if "control" in contract:
        ctrl = contract["control"]
        require(isinstance(ctrl, dict) and set(ctrl) == {"desk", "id", "revision"}
                and ctrl["revision"] == contract["contract_revision"] and ctrl["desk"] != desk
                and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", ctrl["desk"])
                and re.fullmatch(r"L-[A-Za-z0-9_-]+", ctrl["id"]),
                "cross-desk control requires an explicit matching deployment revision")


def targets(body, desk):
    envelope, rows = gate.split(body)
    selected = [r for r in rows if r.get("role") == "target"]
    require(envelope in (None, desk) and selected and all(r.get("desk") == desk for r in rows)
            and all(gate.badge(t, "id", "statement") and re.fullmatch(r"L-[A-Za-z0-9_-]+", t["id"])
                    and t.get("challenge_only") is True and t.get("visibility", "public") == "public"
                    for t in selected) and len({t["id"] for t in selected}) == len(selected),
            "expected public challenge_only=true targets from one desk")
    return selected


def get_json(call, path):
    code, text = call("GET", path)
    require(code == 200, f"routing GET failed ({code})")
    value = json.loads(text, object_pairs_hook=gate.unique)
    require(isinstance(value, dict) and not value.get("error") and value.get("ok") is not False,
            "invalid routing read")
    return value


def check_desk(call, desk):
    profile = get_json(call, "/api/v1/desks/" + desk)
    require(profile.get("slug") == desk and profile.get("origin") == "dynamic"
            and profile.get("visibility") == "public", "expected a public dynamic desk")


def verify_public(call, fetch, desk, ids, expected=None):
    mixed, all_pages = fetch(None, desk=desk)
    ordinary, filtered = fetch(None, desk=desk, exclude_challenges=True)
    require(all_pages["complete"] and filtered["complete"]
            and all(type(r.get("challenge_only")) is bool for r in mixed.values())
            and all(r.get("challenge_only") is False for r in ordinary.values())
            and {k for k, r in mixed.items() if not r["challenge_only"]} == ordinary.keys(),
            "mixed and ordinary-only pages are incomplete or inconsistent")
    receipts = {}
    for tid in ids:
        detail = get_json(call, "/api/v1/tasks/" + tid)
        for row in (detail, mixed.get(tid, {})):
            require(row.get("desk") == desk and row.get("id") == tid and row.get("origin") == "dynamic"
                    and row.get("status") == "open" and row.get("visibility") == "public"
                    and row.get("role") == "target" and row.get("challenge_only") is True,
                    f"{tid}: missing public dynamic target or challenge flag")
            if expected:
                gate.compare_task(expected[tid], row)
        board = get_json(call, f"/problems/{desk}/api/task-page?state=target&lang=zh&limit=20&focus={tid}")
        require(any(isinstance(r, dict) and r.get("id") == tid and r.get("role") == "target"
                    and r.get("challenge_only") is True for r in board.get("gaps", [])),
                f"{tid}: missing from public target board")
        receipts[tid] = {"detail": gate.digest(detail), "board": gate.digest(board)}
    return dict(desk=desk, mixed=gate.digest(mixed), ordinary=gate.digest(ordinary), targets=receipts)


def collect(args, base, call, fetch):
    require(args.out and args.collector and args.collector.strip() and args.contract,
            "provide --out, --collector and --contract")
    desk = args.desk
    body = gate.load(args.first or args.verify)
    batch = targets(body, desk)
    pending = pending_file(base, desk)
    if pending.exists():
        require(args.verify and pending.read_text(encoding="utf-8") == gate.digest(body),
                "readback pending for a different request")
    if args.first:
        require(not pending.with_suffix(".verified").exists(), "first batch already verified")
    contract = gate.load(args.contract)
    validate_contract(contract, base, desk, datetime.now(timezone.utc))
    check_desk(call, desk)
    policy = get_json(call, "/api/v1/policy")
    require(policy.get("policy_version") == contract["policy_version"], "policy version mismatch")
    if "challenge_routing" in policy:
        live = policy["challenge_routing"]
        require(isinstance(live, dict) and live.get("contract_revision") == contract["contract_revision"]
                and isinstance(live.get("capabilities"), dict)
                and all(live["capabilities"].get(k) is True for k in CAPABILITIES),
                "live challenge routing policy conflicts with release evidence")
    rows, report = fetch("all", desk=desk)
    obs = routing_observation(desk, rows, report)
    require(obs["observation"] != "INCOMPLETE", "incomplete full desk baseline")
    obs.update(schema="challenge-routing-v1", base=base, mode="first" if args.first else "verified",
               collector=args.collector, request_sha256=gate.digest(body), policy_sha256=gate.digest(policy),
               contract=contract, target_ids=sorted(t["id"] for t in batch))
    if args.first:
        require(obs["observation"] in ("EMPTY_DESK", "NO_VISIBLE_CHALLENGE")
                and not rows.keys() & set(obs["target_ids"]), "already visible, inspect IDs and use --verify")
        if "control" in contract:
            ctrl = contract["control"]
            check_desk(call, ctrl["desk"])
            obs["control_readback"] = verify_public(call, fetch, ctrl["desk"], [ctrl["id"]])
    else:
        for task in batch:
            gate.compare_task(task, rows.get(task["id"], {}))
        obs["readback"] = verify_public(call, fetch, desk, obs["target_ids"], {t["id"]: t for t in batch})
    obs["observed_utc"] = datetime.now(timezone.utc).isoformat()
    return obs


def valid_hash(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)


def pending_file(base, desk):
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return root / "goldbach-research-loop" / (gate.digest([base.rstrip("/"), desk]) + ".pending")


def guard_batch(body, base, review, reserve):
    """Reserve once before a real first POST, including ambiguous network outcomes."""
    rows = [r for r in gate.split(body)[1] if r.get("role") == "target"]
    if not rows:
        return
    first = []
    for row in rows:
        check = review["tasks"][row["id"]]["gates"]["track_b_routing"]
        if check["routing"].get("mode") == "first":
            first.append(check["evidence"][0]["sha256"])
        require(not pending_file(base, row["desk"]).exists(), "readback pending: run routing --verify on original batch")
    if first:
        require(len(set(first)) == 1 and len(first) == len(rows),
                "all targets in a first batch need the same observation")
        path = pending_file(base, rows[0]["desk"])
        require(not path.with_suffix(".verified").exists(), "first batch already verified, use its readback")
        if reserve:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as pending:
                pending.write(gate.digest(body))


def acknowledge(proof):
    """Only a complete, saved readback for the original request ends its hold."""
    path = pending_file(proof["base"], proof["desk"])
    if path.exists():
        require(path.read_text(encoding="utf-8") == proof["request_sha256"], "different first batch pending")
        path.replace(path.with_suffix(".verified"))


def reject_unreviewed_observations(content):
    """Legacy manual same-desk evidence may not relabel automated UNKNOWNs as signed checks."""
    for raw in content:
        try:
            doc = json.loads(raw)
        except (UnicodeError, ValueError):
            continue
        if isinstance(doc, dict) and (doc.get("schema") == "challenge-routing-v1"
                                      or doc.get("track_b_routing") == "UNKNOWN"):
            raise ValueError("bind the observation and reviewer approval using --routing and --approval")


def check_readback(receipt, desk, ids):
    require(isinstance(receipt, dict) and receipt.get("desk") == desk
            and valid_hash(receipt.get("mixed")) and valid_hash(receipt.get("ordinary"))
            and isinstance(receipt.get("targets"), dict) and set(receipt["targets"]) == set(ids)
            and all(isinstance(r, dict) and valid_hash(r.get("detail")) and valid_hash(r.get("board"))
                    for r in receipt["targets"].values()), "missing or partial target readback")


def check_review(check, content, body, base, desk, authors, now):
    """Recheck the archived bytes at BOTH boundaries, including direct library calls."""
    require(len(content) == 2, "need observation and independent approval")
    obs, decision = (json.loads(raw, object_pairs_hook=gate.unique) for raw in content)
    require(isinstance(obs, dict) and obs.get("schema") == "challenge-routing-v1"
            and obs.get("base") == base and obs.get("desk") == desk
            and gate.badge(obs, "collector", "observed_utc") and valid_hash(obs.get("policy_sha256"))
            and valid_hash(obs.get("visible_task_sha256")) and valid_hash(obs.get("request_sha256"))
            and obs.get("claim_checked") is False and obs.get("track_b_routing") == "UNKNOWN",
            "wrong or incomplete site/desk observation")
    contract = obs.get("contract")
    validate_contract(contract, base, desk, now)
    require(check["routing"] == dict(mode=obs.get("mode"), desk=desk, cohort="dynamic",
                                     contract_revision=contract["contract_revision"]),
            "routing mode or contract revision mismatch")
    observed = gate.time_at(obs["observed_utc"])
    require(gate.time_at(contract["checked_at"]) <= observed <= gate.time_at(check["checked_at"]) <= now,
            "approval must follow observation of the attested deployment")
    require(isinstance(decision, dict) and decision.get("observation_sha256") == gate.digest(obs)
            and decision.get("request_sha256") == gate.digest(body)
            and all(decision.get(k) == check[k] for k in ("reviewer", "checked_at", "status", "judgment")),
            "approval does not match observation, reviewer or request")
    norm = lambda s: s.strip().casefold().lstrip("@")
    require(norm(check["reviewer"]) and norm(check["reviewer"]) not in {
        norm(a) for a in [obs["collector"], *authors]}, "routing reviewer must be independent of collector and authors")
    coverage = obs.get("coverage")
    require(isinstance(coverage, dict) and coverage.get("complete") is True and coverage.get("summary") is False
            and coverage.get("desk") == desk and coverage.get("status_filter") == "all"
            and coverage.get("query") is None and coverage.get("shortfalls") == []
            and type(coverage.get("collected")) is int and coverage["collected"] >= 0
            and coverage.get("api_total") == coverage["collected"] and obs.get("missing_flag_count") == 0,
            "need complete unfiltered all-status coverage")
    ids = obs.get("target_ids")
    require(isinstance(ids, list) and ids and all(gate.present(tid) for tid in ids)
            and len(ids) == len(set(ids)), "missing or repeated target IDs")
    batch = targets(body, desk)
    if obs["mode"] == "first":
        expected = "NO_VISIBLE_CHALLENGE" if coverage["collected"] else "EMPTY_DESK"
        require(obs.get("observation") == expected and obs.get("visible_challenge_ids") == []
                and obs["request_sha256"] == gate.digest(body) and ids == sorted(t["id"] for t in batch),
                "first challenge requires this exact batch and no visible challenges")
        if "control" in contract:
            ctrl = contract["control"]
            check_readback(obs.get("control_readback"), ctrl["desk"], [ctrl["id"]])
    else:
        require(obs["mode"] == "verified" and obs.get("observation") == "VISIBLE_CHALLENGES"
                and set(ids) <= set(obs.get("open_dynamic_targets", []))
                and set(ids) <= set(obs.get("visible_challenge_ids", [])), "no verified targets on this desk")
        check_readback(obs.get("readback"), desk, ids)
