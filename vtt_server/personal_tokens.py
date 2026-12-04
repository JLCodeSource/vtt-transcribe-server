"""Personal API tokens: how they are made, recognised and hashed (the routes are in ``routes/tokens.py``)."""

import hashlib
import secrets
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server.models import PersonalAccessToken, User

TOKEN_PREFIX = "vtt_pat_"  # noqa: S105 (a label, not a secret): tells a personal token from a JWT at a glance
LIST_PREFIX_LENGTH = len(TOKEN_PREFIX) + 4


def new_token() -> str:
    """A fresh token: the label plus 256 random bits."""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """What is stored in place of the token. SHA-256 is enough because the token itself is random, not a password."""
    return hashlib.sha256(token.encode()).hexdigest()


def _expired(row: PersonalAccessToken) -> bool:
    if row.expires_at is None:
        return False
    expires_at = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)  # SQLite drops the zone
    return expires_at <= datetime.now(UTC)


async def user_for_token(db: AsyncSession, token: str) -> User | None:
    """The user a personal token belongs to (and note the use), or None if it is unknown, revoked or expired.

    This only identifies the user. Whether they may use the API (active, approved, no password change pending) is
    decided afterwards by the same ``_require_usable`` gate every route already goes through.
    """
    row = (
        await db.execute(select(PersonalAccessToken).where(PersonalAccessToken.token_hash == hash_token(token)))
    ).scalar_one_or_none()
    if row is None or _expired(row):
        return None
    user = (await db.execute(select(User).where(User.id == row.user_id))).scalar_one_or_none()
    if user is None:
        return None
    row.last_used_at = datetime.now(UTC)
    await db.commit()
    return user
