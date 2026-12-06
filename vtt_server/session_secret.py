"""The secret that signs the OAuth state cookie (``SESSION_SECRET``)."""

import logging
import os

logger = logging.getLogger(__name__)

MIN_SESSION_SECRET_LENGTH = 32


def resolve_session_secret(raw: str | None, environment: str) -> str:
    """The secret to sign session cookies with, or a ``RuntimeError`` when the setting is unsafe.

    A short secret is refused everywhere. A missing one is refused in production, because a per-process random secret
    breaks the OAuth state cookie across restarts and across workers; elsewhere it falls back to a random one.
    """
    if raw:
        if len(raw) < MIN_SESSION_SECRET_LENGTH:
            msg = (
                f"SESSION_SECRET must be at least {MIN_SESSION_SECRET_LENGTH} characters long "
                "(scripts/generate_secrets.py makes a good one)."
            )
            raise RuntimeError(msg)
        return raw
    if environment == "production":
        msg = (
            "SESSION_SECRET must be set when ENVIRONMENT=production, the same value for every worker "
            "(scripts/generate_secrets.py makes a good one)."
        )
        raise RuntimeError(msg)
    logger.warning(
        "SESSION_SECRET not set - using a random one for this process. Sign-in through Google or GitHub fails across "
        "restarts and workers. Set SESSION_SECRET."
    )
    return os.urandom(32).hex()
