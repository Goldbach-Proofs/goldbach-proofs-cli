"""Goldbach CLI package (zero external dependencies)."""

__version__ = "2.8.0"

from . import (
    archive_submit,
    catalogue,
    config,
    desks,
    entrypoint,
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
