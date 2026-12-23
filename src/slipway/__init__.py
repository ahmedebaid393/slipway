"""Slipway: local-first AI engineering delivery console and workflow engine."""

from __future__ import annotations

__version__ = "1.0.0"
APP_NAME = "Slipway"
BUNDLE_ID_APP = "dev.slipway.app"
BUNDLE_ID_DASHBOARD = "dev.slipway.dashboard"
REPO_URL = "https://github.com/ahmedebaid393/slipway"
PR_MARKER = "slipway:"


class SlipwayError(Exception):
    """Domain error with an associated HTTP-compatible status code."""

    def __init__(self, message: str, code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


__all__ = [
    "APP_NAME",
    "BUNDLE_ID_APP",
    "BUNDLE_ID_DASHBOARD",
    "PR_MARKER",
    "REPO_URL",
    "SlipwayError",
    "__version__",
]
