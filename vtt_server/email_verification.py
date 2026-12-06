"""Proof that an account's owner can read mail sent to its address: a single-use, time-limited link.

The link carries a random token; only its SHA-256 is stored on the user, so a copy of the database cannot be turned into
working links. The link also sets the password: sign-up stores none, and confirming takes the one the link-holder
chooses, so nobody who merely typed an address can pick the password its owner then confirms. Verification is required
only while the server can send email (``mailer.email_configured``): without SMTP no link can be delivered, so sign-ups
are recorded as verified and the administrator's approval is the only check.
"""

import hashlib
import os
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server import mailer
from vtt_server.auth import get_password_hash
from vtt_server.models import User

DEFAULT_LINK_HOURS = 24
DEFAULT_ACCOUNT_DAYS = 7
CHECK_YOUR_EMAIL = "Check your email: confirm your address with the link we sent before signing in."
BAD_LINK = "This link is not valid or has expired. Ask for a new one."


def verification_required() -> bool:
    """Whether a new password sign-up must verify its email (only when the server can send the link)."""
    return mailer.email_configured()


def link_lifetime() -> timedelta:
    """How long a verification link works (``VTT_EMAIL_VERIFY_HOURS``, default 24)."""
    try:
        hours = float(os.getenv("VTT_EMAIL_VERIFY_HOURS") or DEFAULT_LINK_HOURS)
    except ValueError:
        hours = DEFAULT_LINK_HOURS
    return timedelta(hours=hours if hours > 0 else DEFAULT_LINK_HOURS)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_link_token(user: User) -> str:
    """Start (or restart) verification for ``user``: store the hashed token and its expiry, return the token to email.

    Any earlier link stops working. The caller commits.
    """
    token = secrets.token_urlsafe(32)
    user.email_verified = False
    user.verification_token_hash = _digest(token)
    user.verification_expires_at = datetime.now(UTC) + link_lifetime()
    return token


def _expired(moment: datetime | None) -> bool:
    if moment is None:
        return True
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)) <= datetime.now(UTC)


async def confirm_token(db: AsyncSession, token: str, password: str) -> User | None:
    """Verify the account the (unused, unexpired) ``token`` belongs to, set its password and spend the token; None if no good.

    The password is the one chosen by whoever holds the link, so one picked earlier by anyone else (an attacker who signed
    up with this address) is replaced and never works.
    """
    query = select(User).where(User.verification_token_hash == _digest(token))
    user = (await db.execute(query)).scalar_one_or_none()
    if user is None or _expired(user.verification_expires_at):
        return None
    user.hashed_password = get_password_hash(password)
    user.email_verified = True
    user.verification_token_hash = None
    user.verification_expires_at = None
    await db.commit()
    return user


def is_unclaimed(user: User) -> bool:
    """Whether ``user`` is a password sign-up whose address nobody has proved: it holds the address but never signed in.

    Such an account blocks nobody. (It cannot have been used: sign-in needs a verified address.)
    """
    return not user.email_verified and user.oauth_provider is None


async def purge_unverified(db: AsyncSession) -> int:
    """Delete unverified password accounts older than ``VTT_UNVERIFIED_ACCOUNT_DAYS`` (default 7; 0 keeps them); the count."""
    try:
        days = float(os.getenv("VTT_UNVERIFIED_ACCOUNT_DAYS") or DEFAULT_ACCOUNT_DAYS)
    except ValueError:
        days = DEFAULT_ACCOUNT_DAYS
    if days <= 0:
        return 0
    stale = select(User).where(
        User.email_verified.is_(False),
        User.oauth_provider.is_(None),
        User.created_at < datetime.now(UTC) - timedelta(days=days),
    )
    accounts = list((await db.execute(stale)).scalars())
    for account in accounts:
        await db.delete(account)
    await db.commit()
    return len(accounts)
