"""Console encoding and structured JSON/text output helpers."""

from __future__ import annotations

import json
import sys
from typing import Any


def ensure_utf8_stdio() -> None:
    """Force UTF-8 on stdout/stderr so Unicode math symbols never crash on Windows."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def print_json(data: Any) -> None:
    """Print pretty-printed UTF-8 JSON to stdout."""
    print(json.dumps(data, indent=2, ensure_ascii=False))


def emit_error(message: str, *, as_json: bool = False, code: str = "error", details: Any = None) -> None:
    """Emit a human-readable or structured JSON error message to stderr."""
    if as_json:
        payload: dict[str, Any] = {"ok": False, "error": code, "message": message}
        if details is not None:
            payload["details"] = details
        print(json.dumps(payload, indent=2, ensure_ascii=False), file=sys.stderr)
        return

    print(message, file=sys.stderr)
    if details:
        print(json.dumps(details, indent=2, ensure_ascii=False), file=sys.stderr)
