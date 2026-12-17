"""Recover direct registration without losing the last usable Desk receipt."""

import hashlib
import json
import secrets

from .config import LEASE_TOKEN, SITE, save
from .http_auth import DeskRefusal


def register_direct(path, state, body, *, problem, handle, replace, register):
    """Stage a replacement key before sending. The caller commits it with the receipt."""
    request = json.dumps([SITE, problem, handle, replace, body], sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(request.encode()).hexdigest()

    def stage():
        token = secrets.token_urlsafe(32)
        pending = {"token": token, "request_sha256": digest}
        save(path, {**state, "pending_direct": pending})
        state["pending_direct"] = pending
        return token

    pending = state.get("pending_direct")
    if (
        isinstance(pending, dict)
        and pending.get("request_sha256") == digest
        and isinstance(pending.get("token"), str)
        and LEASE_TOKEN.fullmatch(pending["token"])
    ):
        token = pending["token"]
    else:
        token = stage() if replace else state["token"]

    try:
        receipt = register(token)
    except DeskRefusal as refusal:
        if refusal.reason not in ("submission_key_conflict", "lease_completed", "lease_released", "lease_expired"):
            raise
        token = stage()
        receipt = register(token)

    # A 2xx response alone is insufficient to recover or upload the new submission.
    if (
        not isinstance(receipt, dict)
        or receipt.get("submitted", True) is not True
        or not isinstance(receipt.get("submission_id"), str)
        or not receipt["submission_id"].strip()
        or not isinstance(receipt.get("already_received", False), bool)
        or (
            not receipt.get("already_received")
            and not all(isinstance(receipt.get(k), str) and receipt[k].strip() for k in ("upload_url", "upload_ticket"))
        )
    ):
        raise SystemExit("Desk returned an invalid submit-direct receipt. Retry the same submission.")
    return token, receipt
