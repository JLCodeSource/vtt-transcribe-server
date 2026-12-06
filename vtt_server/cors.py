"""Cross-origin access: nothing is allowed unless CORS_ORIGINS lists it."""

from fastapi import FastAPI


def configure_cors(app: FastAPI, raw: str | None) -> None:
    """Allow the origins in ``raw`` (comma-separated) to call ``app`` with credentials."""
