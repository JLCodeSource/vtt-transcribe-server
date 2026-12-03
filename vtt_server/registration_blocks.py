"""Blocked registrations: emails and OAuth identities an administrator has refused for good."""

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server.email_address import normalize_email
from vtt_server.models import BlockedRegistration, User

BLOCKED_DETAIL = "This email cannot register here."


async def is_blocked(db: AsyncSession, email: str | None, provider: str | None = None, subject: str | None = None) -> bool:
    """Whether a sign-up with this email (in any letter case), or this provider + subject, was blocked."""
    matches = []
    if email:
        matches.append(BlockedRegistration.email == normalize_email(email))
    if provider and subject:
        matches.append(and_(BlockedRegistration.oauth_provider == provider, BlockedRegistration.oauth_subject == subject))
    if not matches:
        return False
    found = await db.execute(select(BlockedRegistration.id).where(or_(*matches)).limit(1))
    return found.scalar_one_or_none() is not None


def block(db: AsyncSession, user: User) -> None:
    """Record ``user``'s email and OAuth identity as blocked (the caller commits)."""
    db.add(
        BlockedRegistration(
            email=normalize_email(user.email), oauth_provider=user.oauth_provider, oauth_subject=user.oauth_subject
        )
    )
