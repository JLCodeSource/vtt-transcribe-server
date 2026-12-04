"""Personal API tokens: a signed-in user makes one for a program (the MCP server, a script) to act as them.

The token is returned once, when it is made, and only its hash is kept. Revoking deletes it.
"""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server import personal_tokens
from vtt_server.auth import get_current_active_user, oauth2_scheme
from vtt_server.database import get_db
from vtt_server.models import PersonalAccessToken, User

router = APIRouter(prefix="/api/tokens", tags=["tokens"])

DEFAULT_EXPIRY_DAYS = 90
MAX_EXPIRY_DAYS = 3650


class TokenCreate(BaseModel):
    """A name to recognise the token by, and how long it lasts (90 days unless told otherwise; null means never)."""

    name: str = Field(min_length=1, max_length=100)
    expires_in_days: int | None = Field(default=DEFAULT_EXPIRY_DAYS, ge=1, le=MAX_EXPIRY_DAYS)  # None: never expires


class TokenView(BaseModel):
    """A token as listed: never the token itself."""

    model_config = {"from_attributes": True}

    id: int
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None

    @field_validator("created_at", "last_used_at", "expires_at")
    @classmethod
    def _utc(cls, moment: datetime | None) -> datetime | None:
        """SQLite hands times back without a zone; they are all UTC, and a client must not read them as local time."""
        return moment.replace(tzinfo=UTC) if moment is not None and moment.tzinfo is None else moment


class TokenCreated(TokenView):
    """The one response that carries the token itself."""

    token: str


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_token(
    body: TokenCreate,
    user: User = Depends(get_current_active_user),
    bearer: str | None = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> TokenCreated:
    """Make a token. Copy it now: it cannot be shown again. Needs a signed-in session, not another token."""
    if bearer and bearer.startswith(personal_tokens.TOKEN_PREFIX):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Sign in to make a token: a token cannot make tokens"
        )
    token = personal_tokens.new_token()
    row = PersonalAccessToken(
        user_id=user.id,
        name=body.name,
        prefix=token[: personal_tokens.LIST_PREFIX_LENGTH],
        token_hash=personal_tokens.hash_token(token),
        expires_at=datetime.now(UTC) + timedelta(days=body.expires_in_days) if body.expires_in_days else None,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return TokenCreated(**TokenView.model_validate(row).model_dump(), token=token)


@router.get("")
async def list_tokens(user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)) -> list[TokenView]:
    """The caller's tokens, newest first."""
    query = select(PersonalAccessToken).where(PersonalAccessToken.user_id == user.id).order_by(PersonalAccessToken.id.desc())
    return [TokenView.model_validate(row) for row in (await db.execute(query)).scalars()]


@router.delete("/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(
    token_id: int, user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)
) -> None:
    """Revoke a token: it stops working at once."""
    row = (
        await db.execute(
            select(PersonalAccessToken).where(PersonalAccessToken.id == token_id, PersonalAccessToken.user_id == user.id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found")
    await db.delete(row)
    await db.commit()
