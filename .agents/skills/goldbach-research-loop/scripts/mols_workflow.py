"""Local MOLS scope/change records, with no network or release operations."""
from copy import deepcopy
import hashlib
import json

SCOPES = ("fixed_sample", "relaxation", "complete_branch", "mother_problem")
STAGES = {"pending", "verifying", "verified", "reintegrated", "not_applicable",
          "no_new_information"}
TERMINAL = {"reintegrated", "not_applicable", "no_new_information"}


def filled(d, *keys):
    return all(isinstance(d.get(k), str) and d[k].strip() for k in keys)


def scope_check(d):
    if not isinstance(d, dict) or not filled(d, "object", "version", "mapping"):
        raise ValueError("missing exact object, version or mapping direction")
    scope, claim = d.get("evidence_scope"), d.get("claim_scope")
    if scope not in SCOPES or claim not in SCOPES or SCOPES.index(claim) > SCOPES.index(scope):
        raise ValueError("claim exceeds evidence scope")
    outcome = str(d.get("outcome", "")).strip().upper()
    if outcome in {"UNKNOWN", "TIMEOUT"} and d.get("asserts_exclusion") is not False:
        raise ValueError("unknown/timeout cannot assert exclusion")
    if scope == "relaxation" and outcome == "FEASIBLE" and d.get("asserts_true_feasible") is not False:
        raise ValueError("relaxation feasible does not prove original feasible")
    if d.get("asserts_exclusion") is True and claim in ("complete_branch", "mother_problem"):
        if d.get("coverage_complete") is not True or not filled(d, "coverage_evidence"):
            raise ValueError("whole branch/parent needs exhaustive coverage evidence")


def dispatch_decision(d):
    """Pre-dispatch screen (a real human owns the implication judgment)."""
    if not isinstance(d, dict):
        raise ValueError("expected dispatch record")
    scope_check(d.get("scope"))
    if d.get("mode") == "blind_idea":
        return "BLIND_NOT_FORMAL_DISPATCH"
    if not filled(d, "parent_obligation", "strong_baseline", "baseline_version",
                  "old_tool_reuse", "new_mechanism", "baseline_relation", "smallest_test",
                  "positive_action", "negative_action", "budget", "stop", "reviewer"):
        raise ValueError("incomplete strongest-baseline comparison")
    relation = d["baseline_relation"]
    if relation == "old_implies_new":
        if d.get("math_delta") != 0:
            raise ValueError("subsumed result has zero math gain")
        if d.get("other_value") in ("shorter_proof", "formal_interface", "compute"):
            if not filled(d, "value_test"):
                raise ValueError("separate proof/interface/compute value needs a test")
            return "REUSE_WITH_VALUE_TEST"
        return "REUSE_STOP"
    if relation not in ("independent", "new_implies_old", "unknown", "different_target"):
        raise ValueError("unknown baseline relation")
    if relation == "unknown":
        return "SMALL_DISCRIMINATOR_ONLY"
    return "ELIGIBLE_FOR_IN_SCOPE_REVIEW"


def fingerprint(e):
    if not filled(e, "task_id", "statement_sha256"):
        raise ValueError("need task id and frozen statement hash")
    if e.get("kind") not in {"proof", "refutation", "partial", "blocker"}:
        raise ValueError("invalid kind")
    ident = e.get("evidence_sha256") or e.get("canonical_submission_id")
    if not ident:
        ident = "unresolved-source:" + str(e.get("source", ""))
    return hashlib.sha256(json.dumps([e["task_id"], e["statement_sha256"], e["kind"], ident],
                                    separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def register(entries, event, now):
    """Idempotent discovery, no mathematical acceptance. Keep same-job aliases."""
    key = fingerprint(event)
    old = entries.get(key)
    if old is None:
        for k, candidate in entries.items():
            same_submission = (event.get("canonical_submission_id")
                               and event["canonical_submission_id"] == candidate.get("canonical_submission_id"))
            same_proof = (event.get("evidence_sha256")
                          and event["evidence_sha256"] == candidate.get("evidence_sha256"))
            if ((same_submission or same_proof) and all(event.get(x) == candidate.get(x) for x in
                                       ("task_id", "statement_sha256", "kind"))
                    and (not event.get("evidence_sha256") or not candidate.get("evidence_sha256")
                         or event["evidence_sha256"] == candidate["evidence_sha256"])):
                key, old = k, candidate
                break
    if old is None and (event.get("canonical_submission_id") or event.get("evidence_sha256")):
        candidates = [(k, v) for k, v in entries.items() if v["status"] == "pending"
                      and not v.get("canonical_submission_id") and not v.get("evidence_sha256")
                      and all(event.get(x) == v.get(x) for x in ("task_id", "statement_sha256", "kind"))]
        if len(candidates) == 1:
            key, old = candidates[0]
    source = event.get("source")
    if old is not None:
        if event.get("contributor") and old.get("contributor") and event["contributor"] != old["contributor"]:
            raise ValueError("conflicting contributor for existing evidence")
        if source and source not in old["sources"]:
            old["sources"].append(source)
        if old["status"] in {"pending", "verifying"}:
            for f in ("canonical_submission_id", "evidence_sha256", "contributor"):
                if not old.get(f) and event.get(f):
                    old[f] = event[f]
        return key
    event_fields = ("task_id", "statement_sha256", "kind", "canonical_submission_id",
                    "evidence_sha256", "contributor", "source", "route_id", "platform_status")
    entries[key] = {k: deepcopy(event[k]) for k in event_fields if k in event}
    entries[key].update(status="pending", first_seen=now, history=[],
                        sources=[source] if source else [], net_new=[])
    return key


def transition(entries, key, update, now):
    if key not in entries:
        raise ValueError("unknown discovery; register it first")
    current = entries[key]
    status = update.get("status")
    if status not in STAGES:
        raise ValueError("invalid processing status")
    previous = current["status"]
    if "history" in update or "net_new" in update:
        raise ValueError("history and net_new are computed by the ledger")
    for field in ("task_id", "statement_sha256", "kind", "canonical_submission_id",
                  "contributor", "evidence_sha256", "verification_stage", "scope"):
        if field in update and current.get(field) is not None and update[field] != current[field]:
            raise ValueError(f"changed {field} requires separately verified evidence")
    if previous in TERMINAL:
        if status == previous and all(current.get(k) == v for k, v in update.items()
                                      if k in ("parent_version", "obligation", "substitution",
                                               "covered", "already_covered", "remaining")):
            return 0
        raise ValueError("terminal record is immutable; append separate correction evidence")
    if previous == "verified" and status in {"pending", "verifying"}:
        raise ValueError("cannot discard a completed verification")
    if not filled(update, "reviewer", "record", "checked_at"):
        raise ValueError("need named action, actual time and evidence record")
    if status in {"verified", "reintegrated"}:
        # These labels record reviewed evidence, not a rerun by this script.
        if not filled(update, "contributor", "verification_stage", "evidence_sha256", "record_sha256"):
            raise ValueError("need verified contribution, phase, evidence and review hashes")
        if update["reviewer"].strip().casefold().lstrip("@") == update["contributor"].strip().casefold().lstrip("@"):
            raise ValueError("non-author required")
        scope_check(update.get("scope"))
    action = {k: update[k] for k in ("reviewer", "record", "record_sha256", "checked_at") if k in update}
    gain = []
    if status == "reintegrated":
        if current["status"] != "verified":
            raise ValueError("record completed independent verification before reintegration")
        if not filled(update, "parent_version", "obligation", "substitution", "remaining"):
            raise ValueError("no actual substitution or residual obligation")
        start, covered = update.get("already_covered"), update.get("covered")
        if not all(isinstance(xs, list) and all(isinstance(x, str) and x.strip() for x in xs)
                   for xs in (start, covered)):
            raise ValueError("give stable old and covered obligation/atom IDs")
        old = set(start)
        for candidate in entries.values():
            if (candidate.get("status") == "reintegrated"
                    and all(candidate.get(f) == update[f] for f in ("parent_version", "obligation"))):
                old.update(candidate.get("covered", []))
        gain = sorted(set(covered) - old)
        for k in ("parent_version", "obligation", "substitution", "remaining", "already_covered", "covered"):
            current[k] = deepcopy(update[k])
        current.update(reintegration_review=action, net_new=gain)
    elif status == "verified":
        if previous == "verified" and current.get("record_sha256"):
            if any(current.get(k) != v for k, v in action.items()):
                raise ValueError("cannot replace verified review")
            return 0
        current.update(action)
        for k in ("evidence_sha256", "contributor", "verification_stage", "scope"):
            current[k] = deepcopy(update[k])
    current.setdefault("history", []).append({"from": previous, "to": status, **action})
    current.update(status=status, last_updated=now)
    return len(gain)


if __name__ == "__main__":
    from desk_response import utf8_output

    utf8_output()
    import argparse
    from pathlib import Path
    from mols_release_gate import load
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("dispatch", "scope"))
    p.add_argument("record")
    args = p.parse_args()
    try:
        value = load(Path(args.record))
        if args.action == "dispatch":
            print(dispatch_decision(value))
        else:
            scope_check(value)
            print("SCOPE_RECORD_OK")
    except (OSError, ValueError) as e:
        p.exit(1, str(e) + "\n")
