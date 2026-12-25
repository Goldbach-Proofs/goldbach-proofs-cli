"""Goldbach CLI package (zero external dependencies)."""

from ._version import __version__

from . import (
    archive_submit,
    catalogue,
    config,
    desks,
    entrypoint,
    heartbeat,
    http_auth,
    lean_guard,
    leck_preflight,
    mcp_server,
    models,
    recovery,
    review,
    submissions,
    v3_control,
)

__all__ = [
    "__version__",
    "archive_submit",
    "catalogue",
    "config",
    "desks",
    "entrypoint",
    "heartbeat",
    "http_auth",
    "lean_guard",
    "leck_preflight",
    "mcp_server",
    "models",
    "recovery",
    "review",
    "submissions",
    "v3_control",
]
