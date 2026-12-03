"""Administrator endpoints for tiers: named plans with a storage allowance, an output retention and a buffer size.

A NULL setting follows the platform (see :class:`vtt_server.models.Tier`). The default tier always exists and cannot
be deleted; a tier that users are on cannot be deleted either.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server.access import policy_or_422
from vtt_server.auth import get_current_admin
from vtt_server.database import get_db
from vtt_server.models import DEFAULT_TIER_NAME, Tier, User
from vtt_server.routes.transcription import reapply_retention

router = APIRouter(prefix="/admin/tiers", tags=["admin"])

NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9 _-]*$"


class TierSettings(BaseModel):
    """The editable settings; ``None`` means "follow the platform"."""

    storage_bytes: int | None = Field(None, ge=0, description="Allowance in bytes; 0 means no limit")
    retention_mode: str | None = Field(None, description="keep | delete | hold")
    retention_days: int | None = None
    buffer_bytes: int | None = Field(None, ge=0, description="Rolling upload buffer in bytes")


class TierCreate(TierSettings):
    """A new tier."""

    name: str = Field(min_length=1, max_length=50, pattern=NAME_PATTERN)


class TierView(TierSettings):
    """A tier as an administrator sees it."""

    name: str
    user_count: int
    is_default: bool


def _view(tier: Tier, user_count: int) -> TierView:
    return TierView(
        name=tier.name,
        storage_bytes=tier.storage_bytes,
        retention_mode=tier.retention_mode,
        retention_days=tier.retention_days,
        buffer_bytes=tier.buffer_bytes,
        user_count=user_count,
        is_default=tier.name == DEFAULT_TIER_NAME,
    )


async def ensure_default_tier(db: AsyncSession) -> None:
    """Create the default tier if start-up has not (a database made without ``init_db``)."""
    if (await db.execute(select(Tier.id).where(Tier.name == DEFAULT_TIER_NAME))).first() is None:
        db.add(Tier(name=DEFAULT_TIER_NAME))
        await db.commit()


async def _user_count(db: AsyncSession, name: str) -> int:
    return int((await db.execute(select(func.count()).select_from(User).where(User.tier_name == name))).scalar_one())


async def get_tier(db: AsyncSession, name: str) -> Tier:
    tier = (await db.execute(select(Tier).where(Tier.name == name))).scalar_one_or_none()
    if tier is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tier not found")
    return tier


def _apply(tier: Tier, values: dict[str, Any]) -> None:
    """Set the given settings on the tier, checking the retention as a whole."""
    for key, value in values.items():
        setattr(tier, key, value)
    if tier.retention_mode is None:
        tier.retention_days = None
    else:
        policy = policy_or_422(tier.retention_mode, tier.retention_days)
        tier.retention_mode, tier.retention_days = policy["mode"], policy["days"]


@router.get("", response_model=list[TierView])
async def list_tiers(
    _admin: Annotated[User, Depends(get_current_admin)], db: Annotated[AsyncSession, Depends(get_db)]
) -> list[TierView]:
    """Every tier, the default first, with how many users are on it."""
    await ensure_default_tier(db)
    tiers = (await db.execute(select(Tier).order_by(Tier.name != DEFAULT_TIER_NAME, Tier.name))).scalars().all()
    return [_view(t, await _user_count(db, t.name)) for t in tiers]


@router.post("", response_model=TierView, status_code=status.HTTP_201_CREATED)
async def create_tier(
    body: TierCreate, _admin: Annotated[User, Depends(get_current_admin)], db: Annotated[AsyncSession, Depends(get_db)]
) -> TierView:
    """Create a tier."""
    await ensure_default_tier(db)
    exists = (await db.execute(select(Tier.id).where(Tier.name == body.name))).first()
    if exists is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A tier with that name already exists")
    tier = Tier(name=body.name)
    _apply(tier, body.model_dump(exclude={"name"}))
    db.add(tier)
    await db.commit()
    return _view(tier, 0)


@router.patch("/{name}", response_model=TierView)
async def edit_tier(
    name: str,
    body: TierSettings,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TierView:
    """Change the settings that are sent (``null`` returns one to the platform's setting). The name never changes."""
    await ensure_default_tier(db)
    tier = await get_tier(db, name)
    _apply(tier, body.model_dump(exclude_unset=True))
    await db.commit()
    for user in (await db.execute(select(User).where(User.tier_name == name))).scalars():
        await reapply_retention(user)
    return _view(tier, await _user_count(db, tier.name))


@router.delete("/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tier(
    name: str, _admin: Annotated[User, Depends(get_current_admin)], db: Annotated[AsyncSession, Depends(get_db)]
) -> None:
    """Delete a tier nobody is on. The default tier stays."""
    if name == DEFAULT_TIER_NAME:
        raise HTTPException(status_code=400, detail="The default tier cannot be deleted")
    tier = await get_tier(db, name)
    if await _user_count(db, name):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Users are on this tier: move them first")
    await db.delete(tier)
    await db.commit()
