"""Administrator endpoints: approve registration requests; review, deactivate, force a password reset for, delete users."""

import secrets
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server import mailer, registration_blocks, retention, usage
from vtt_server.access import policy_or_422, storage_cap
from vtt_server.auth import approve_pending, get_current_admin, get_password_hash, password_problem
from vtt_server.database import get_db
from vtt_server.models import APPROVAL_APPROVED, APPROVAL_PENDING, TranscriptionJob, User
from vtt_server.routes.admin_tiers import ensure_default_tier, get_tier
from vtt_server.routes.transcription import purge_job, purge_user_jobs, reapply_retention

router = APIRouter(prefix="/admin", tags=["admin"])

EMAIL_NOT_VERIFIED = "This account's email is not verified yet, so it cannot be approved."


class AdminUser(BaseModel):
    """A user as seen by an administrator (never includes the password hash)."""

    id: int
    email: str
    is_active: bool
    is_superuser: bool
    must_change_password: bool
    oauth_provider: str | None
    approval: str
    email_verified: bool
    tier: str
    storage_used_bytes: int
    storage_cap_bytes: int | None
    retention: dict[str, Any]  # the policy new jobs get, with the override and tier applied
    retention_override: dict[str, Any] | None
    created_at: str
    job_count: int


class UserList(BaseModel):
    """A page of users."""

    total: int
    users: list[AdminUser]


class RegistrationRequest(BaseModel):
    """An account waiting for approval: who, how they signed up ("password" or the OAuth provider) and when."""

    id: int
    email: str
    provider: str
    email_verified: bool
    requested_at: str


class RequestList(BaseModel):
    """Every pending registration request, oldest first."""

    count: int
    requests: list[RegistrationRequest]


class TierAssignment(BaseModel):
    """The name of the tier to put a user on."""

    tier: str


class RetentionOverride(BaseModel):
    """keep | delete | hold (+ days); "default" removes the override."""

    mode: str
    days: int | None = None


class PasswordResetRequest(BaseModel):
    """Optional temporary password; one is generated when omitted."""

    temporary_password: str | None = None


class PasswordResetResponse(BaseModel):
    """The temporary password, shown once."""

    user_id: int
    temporary_password: str
    must_change_password: bool = True


def _override(user: User) -> dict[str, Any] | None:
    mode = user.override_retention_mode
    return None if mode is None else {"mode": mode, "days": user.override_retention_days}


def _iso(moment: datetime | None) -> str:
    return moment.isoformat() if moment else ""


def _view(user: User, job_count: int, storage_used: int) -> AdminUser:
    return AdminUser(
        id=user.id,
        email=user.email,
        is_active=user.is_active,
        is_superuser=user.is_superuser,
        must_change_password=user.must_change_password,
        oauth_provider=user.oauth_provider,
        approval=user.approval,
        email_verified=user.email_verified,
        tier=user.tier_name,
        storage_used_bytes=storage_used,
        storage_cap_bytes=storage_cap(user),
        retention=retention.resolve_for(user),
        retention_override=_override(user),
        created_at=_iso(user.created_at),
        job_count=job_count,
    )


async def _job_count(db: AsyncSession, user_id: int) -> int:
    query = select(func.count()).select_from(TranscriptionJob).where(TranscriptionJob.user_id == user_id)
    return int((await db.execute(query)).scalar_one())


async def _view_of(db: AsyncSession, user: User) -> AdminUser:
    """The administrator's view of one user, with their job count looked up."""
    return _view(user, await _job_count(db, user.id), (await usage.of_user(user.id)).audio)


async def _get_user(db: AsyncSession, user_id: int) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


async def _other_active_admins(db: AsyncSession, excluding_id: int) -> int:
    query = (
        select(func.count())
        .select_from(User)
        .where(User.is_superuser.is_(True), User.is_active.is_(True), User.id != excluding_id)
    )
    return int((await db.execute(query)).scalar_one())


async def _pending_user(db: AsyncSession, user_id: int) -> User:
    """The account, if it is waiting for approval (404 otherwise, so a request can only be decided once)."""
    user = await db.get(User, user_id)
    if user is None or user.approval != APPROVAL_PENDING:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No pending request for this account")
    return user


def _require_verified(user: User) -> None:
    """409 unless the account's email is verified: nobody is approved on an address they have not proved is theirs."""
    if not user.email_verified:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=EMAIL_NOT_VERIFIED)


async def _decline(db: AsyncSession, user: User, background: BackgroundTasks, *, block: bool) -> None:
    """Delete a pending account (recording its identity as blocked if asked) and queue the short notice."""
    if block:
        registration_blocks.block(db, user)
    await db.delete(user)
    await db.commit()
    background.add_task(mailer.send_declined, user.email)


@router.get("/requests", response_model=RequestList)
async def list_requests(
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> RequestList:
    """Registration requests waiting for an administrator, oldest first, with their count."""
    query = select(User).where(User.approval == APPROVAL_PENDING).order_by(User.created_at, User.id)
    pending = (await db.execute(query)).scalars().all()
    requests = [
        RegistrationRequest(
            id=u.id,
            email=u.email,
            provider=u.oauth_provider or "password",
            email_verified=u.email_verified,
            requested_at=_iso(u.created_at),
        )
        for u in pending
    ]
    return RequestList(count=len(requests), requests=requests)


@router.post("/requests/{user_id}/approve", response_model=AdminUser)
async def approve_request(
    user_id: int,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    background: BackgroundTasks,
) -> AdminUser:
    """Activate a pending account and email its owner."""
    user = await _pending_user(db, user_id)
    _require_verified(user)
    await approve_pending(db, user)
    background.add_task(mailer.send_approved, user.email)
    return await _view_of(db, user)


@router.post("/requests/{user_id}/reject", status_code=status.HTTP_204_NO_CONTENT)
async def reject_request(
    user_id: int,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    background: BackgroundTasks,
) -> None:
    """Delete a pending account and send its owner a short notice. They may ask again."""
    await _decline(db, await _pending_user(db, user_id), background, block=False)


@router.post("/requests/{user_id}/block", status_code=status.HTTP_204_NO_CONTENT)
async def block_request(
    user_id: int,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    background: BackgroundTasks,
) -> None:
    """Reject a pending account and refuse its email and OAuth identity from now on."""
    await _decline(db, await _pending_user(db, user_id), background, block=True)


@router.get("/users", response_model=UserList)
async def list_users(
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    q: str | None = Query(None, description="Substring of the email"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> UserList:
    """List users, newest first, optionally filtered by email."""
    where = []
    if q:
        where.append(User.email.ilike(f"%{q}%"))
    total = int((await db.execute(select(func.count()).select_from(User).where(*where))).scalar_one())
    page = select(User).where(*where).order_by(User.id.desc()).limit(limit).offset(offset)
    rows = (await db.execute(page)).scalars().all()
    count_query = (
        select(TranscriptionJob.user_id, func.count())
        .where(TranscriptionJob.user_id.in_([u.id for u in rows]))
        .group_by(TranscriptionJob.user_id)
    )
    counts = dict((await db.execute(count_query)).all())
    used = await usage.by_user(u.id for u in rows)
    return UserList(total=total, users=[_view(u, counts.get(u.id, 0), used.get(u.id, usage.Usage()).audio) for u in rows])


@router.get("/users/{user_id}", response_model=AdminUser)
async def get_user(
    user_id: int,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AdminUser:
    """One user's details."""
    user = await _get_user(db, user_id)
    return await _view_of(db, user)


@router.put("/users/{user_id}/tier", response_model=AdminUser)
async def set_user_tier(
    user_id: int,
    body: TierAssignment,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AdminUser:
    """Put a user on a tier. Their allowance and default retention follow it from the next action."""
    await ensure_default_tier(db)
    user = await _get_user(db, user_id)
    user.tier = await get_tier(db, body.tier)
    await db.commit()
    await reapply_retention(user)
    return await _view_of(db, user)


@router.put("/users/{user_id}/retention", response_model=AdminUser)
async def set_user_retention(
    user_id: int,
    body: RetentionOverride,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AdminUser:
    """Force a retention policy for a user (it beats their own choices and their tier), or clear it with "default"."""
    user = await _get_user(db, user_id)
    if body.mode == "default":
        user.override_retention_mode = user.override_retention_days = None
    else:
        policy = policy_or_422(body.mode, body.days)
        user.override_retention_mode, user.override_retention_days = policy["mode"], policy["days"]
    await db.commit()
    await reapply_retention(user)
    return await _view_of(db, user)


@router.post("/users/{user_id}/deactivate", response_model=AdminUser)
async def deactivate_user(
    user_id: int,
    admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AdminUser:
    """Block a user from signing in or using the API. Their data is kept."""
    user = await _get_user(db, user_id)
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own account")
    if user.is_superuser and await _other_active_admins(db, user.id) == 0:
        raise HTTPException(status_code=400, detail="Cannot deactivate the last active administrator")
    user.is_active = False
    await db.commit()
    return await _view_of(db, user)


@router.post("/users/{user_id}/activate", response_model=AdminUser)
async def activate_user(
    user_id: int,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AdminUser:
    """Re-enable a deactivated user."""
    user = await _get_user(db, user_id)
    user.is_active = True
    await db.commit()
    return await _view_of(db, user)


@router.post("/users/{user_id}/reset-password", response_model=PasswordResetResponse)
async def force_password_reset(
    user_id: int,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    body: PasswordResetRequest | None = None,
) -> PasswordResetResponse:
    """Set a temporary password and require a change at next sign-in. The temporary password is returned once."""
    user = await _get_user(db, user_id)
    if user.oauth_provider is not None:
        raise HTTPException(status_code=400, detail="This account signs in with an external provider and has no password")
    temporary = (body.temporary_password if body else None) or secrets.token_urlsafe(12)
    if problem := password_problem(temporary):
        raise HTTPException(status_code=400, detail=problem)
    user.hashed_password = get_password_hash(temporary)
    user.must_change_password = True
    await db.commit()
    return PasswordResetResponse(user_id=user.id, temporary_password=temporary)


@router.post("/users/{user_id}/make-admin", response_model=AdminUser)
async def make_admin(
    user_id: int,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AdminUser:
    """Grant administrator rights (which also approves a pending account: administrators are always approved)."""
    user = await _get_user(db, user_id)
    _require_verified(user)
    user.is_superuser = True
    user.approval = APPROVAL_APPROVED
    await db.commit()
    return await _view_of(db, user)


@router.post("/users/{user_id}/remove-admin", response_model=AdminUser)
async def remove_admin(
    user_id: int,
    admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AdminUser:
    """Revoke administrator rights (not your own, and never the last administrator)."""
    user = await _get_user(db, user_id)
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="You cannot remove your own administrator rights")
    if user.is_superuser and await _other_active_admins(db, user.id) == 0:
        raise HTTPException(status_code=400, detail="Cannot remove the last active administrator")
    user.is_superuser = False
    await db.commit()
    return await _view_of(db, user)


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: int,
    admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> None:
    """Permanently delete a user, their API keys, job history and stored job files."""
    user = await _get_user(db, user_id)
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="You cannot delete your own account")
    if user.is_superuser and await _other_active_admins(db, user.id) == 0:
        raise HTTPException(status_code=400, detail="Cannot delete the last active administrator")
    job_ids = (await db.execute(select(TranscriptionJob.job_id).where(TranscriptionJob.user_id == user.id))).scalars().all()
    await db.delete(user)
    await db.commit()
    for job_id in job_ids:
        purge_job(job_id)
    purge_user_jobs(user.id)
