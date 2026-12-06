"""Cross-origin access: nothing is allowed unless CORS_ORIGINS lists it."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware


def configure_cors(app: FastAPI, raw: str | None) -> None:
    """Allow the origins in ``raw`` (comma-separated) to call ``app`` with credentials.

    With no origins listed no CORS middleware is added, so browsers refuse every cross-origin call. ``*`` is
    refused: credentials are never combined with a wildcard.
    """
    origins = [origin.strip() for origin in (raw or "").split(",") if origin.strip()]
    if "*" in origins:
        msg = "CORS_ORIGINS must list explicit origins; '*' is not allowed with credentials"
        raise ValueError(msg)
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
