"""Personal API tokens: how they are made, recognised and hashed (the routes are in ``routes/tokens.py``)."""

import hashlib
import secrets

TOKEN_PREFIX = "vtt_pat_"  # noqa: S105 (a label, not a secret): tells a personal token from a JWT at a glance
LIST_PREFIX_LENGTH = len(TOKEN_PREFIX) + 4


def new_token() -> str:
    """A fresh token: the label plus 256 random bits."""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """What is stored in place of the token. SHA-256 is enough because the token itself is random, not a password."""
    return hashlib.sha256(token.encode()).hexdigest()
