"""Goldbach CLI package (zero external dependencies)."""

__version__ = "2.7.1"

from . import (
    archive_submit,
    catalogue,
    config,
    entrypoint,
    http_auth,
    lean_guard,
    leck_preflight,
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
    "entrypoint",
    "http_auth",
    "lean_guard",
    "leck_preflight",
    "models",
    "recovery",
    "review",
    "submissions",
    "v3_control",
]
