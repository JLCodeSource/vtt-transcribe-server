"""The one rule about administrators: the last active one can never be demoted, deactivated or deleted.

The ``manage`` command and the admin API both ask here, so the rule lives in one place.
"""

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server.models import User

ACTIVE_ADMIN = and_(User.is_superuser.is_(True), User.is_active.is_(True))  # the one meaning of "active administrator"


async def other_active_admins(db: AsyncSession, excluding_id: int) -> int:
    """How many active administrators there are besides this account."""
    query = select(func.count()).select_from(User).where(ACTIVE_ADMIN, User.id != excluding_id)
    return int((await db.execute(query)).scalar_one())


async def is_last_active_admin(db: AsyncSession, user: User) -> bool:
    """True when this account is an administrator and no other active administrator exists."""
    return user.is_superuser and await other_active_admins(db, user.id) == 0
