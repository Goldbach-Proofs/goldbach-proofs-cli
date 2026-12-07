"""Goldbach CLI package (zero external dependencies)."""

__version__ = "2.2.0"

from . import (
    archive_submit,
    catalogue,
    config,
    entrypoint,
    http_auth,
    lean_guard,
    models,
    recovery,
    review,
    submissions,
)

__all__ = [
    "__version__",
    "archive_submit",
    "catalogue",
    "config",
    "entrypoint",
    "http_auth",
    "lean_guard",
    "models",
    "recovery",
    "review",
    "submissions",
]
