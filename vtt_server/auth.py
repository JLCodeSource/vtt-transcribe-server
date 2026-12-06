"""Authentication and authorization utilities."""

import functools
import hashlib
import hmac
import os
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Query, status
from fastapi.security import OAuth2PasswordBearer
from jwt import PyJWTError as JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server import tickets
from vtt_server.database import get_db
from vtt_server.email_address import normalize_email
from vtt_server.models import APPROVAL_APPROVED, APPROVAL_PENDING, User
from vtt_server.personal_tokens import TOKEN_PREFIX, user_for_token

# Security configuration
MIN_SECRET_KEY_BYTES = 32
# 64+ bytes, because HS512 wants a key as long as its hash. Public: never accepted outside development mode.
DEV_SECRET_KEY = "development-secret-key-do-not-use-in-production-" + "0123456789abcdef" * 2
SECRET_KEY = os.getenv("SECRET_KEY")
_dev_mode = os.getenv("VTT_TRANSCRIBE_DEV_MODE", "").lower() in {"1", "true", "yes"}
if not SECRET_KEY:
    if not _dev_mode:
        msg = (
            "SECRET_KEY environment variable must be set for JWT signing. "
            "To use the built-in development key, explicitly set VTT_TRANSCRIBE_DEV_MODE=1."
        )
        raise RuntimeError(msg)
    SECRET_KEY = DEV_SECRET_KEY
elif SECRET_KEY == DEV_SECRET_KEY and not _dev_mode:
    msg = "SECRET_KEY is the public development key: generate your own (scripts/generate_secrets.py)."
    raise RuntimeError(msg)
elif len(SECRET_KEY.encode()) < MIN_SECRET_KEY_BYTES:
    msg = f"SECRET_KEY must be at least {MIN_SECRET_KEY_BYTES} bytes long (scripts/generate_secrets.py makes a good one)."
    raise RuntimeError(msg)
ALGORITHM = os.getenv("JWT_ALGORITHM", "HS512") or "HS512"
if ALGORITHM in {"ES256", "ES384", "ES512"}:
    msg = (
        "ECDSA JWT algorithms are not permitted due upstream python-ecdsa security risk. Use HS512 (default), HS256 or HS384."
    )
    raise RuntimeError(msg)
if ALGORITHM not in {"HS256", "HS384", "HS512"}:
    msg = f"JWT_ALGORITHM must be HS256, HS384 or HS512 (got {ALGORITHM!r}): the key is a shared secret."
    raise RuntimeError(msg)
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))

# Password hashing
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_BYTES = 72  # bcrypt ignores everything after the 72nd byte
PASSWORD_TOO_LONG = f"Password must be at most {MAX_PASSWORD_BYTES} bytes"


def password_problem(password: str) -> str | None:
    """Why a new password is not acceptable, or None. One rule for sign-up, change-password and administrator reset."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters"
    if len(password.encode()) > MAX_PASSWORD_BYTES:
        return PASSWORD_TOO_LONG
    return None


# OAuth2 scheme for token authentication
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/token", auto_error=False)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its bcrypt hash.

    Like every bcrypt, only the first 72 bytes count, so an account whose password was set before the limit was
    enforced keeps working; new passwords over the limit are refused by ``password_problem`` and ``get_password_hash``.
    """
    return bcrypt.checkpw(plain_password.encode()[:MAX_PASSWORD_BYTES], hashed_password.encode())


def get_password_hash(password: str) -> str:
    """Hash a password with bcrypt (cost 12). Refuses more than 72 bytes rather than silently truncating them."""
    encoded = password.encode()
    if len(encoded) > MAX_PASSWORD_BYTES:
        raise ValueError(PASSWORD_TOO_LONG)
    return bcrypt.hashpw(encoded, bcrypt.gensalt()).decode()


def create_access_token(data: dict[str, str | datetime], expires_delta: timedelta | None = None) -> str:
    """Create a JWT access token."""
    to_encode = data.copy()
    # Convert datetime objects to ISO format strings for JSON serialization
    for key, value in to_encode.items():
        if isinstance(value, datetime):
            to_encode[key] = value.isoformat()
    expire = datetime.now(UTC) + expires_delta if expires_delta else datetime.now(UTC) + timedelta(minutes=15)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)  # type: ignore[arg-type]


def password_version(user: User) -> str:
    """A short fingerprint of the user's current password hash, carried in their tokens.

    Changing the password changes the hash and so the fingerprint, which cancels every token issued before. The hash
    itself never leaves the server: this is a one-way digest of it.
    """
    return hashlib.sha256(user.hashed_password.encode()).hexdigest()[:16]


def issue_token(user: User) -> str:
    """A signed access token for ``user``, valid for ``ACCESS_TOKEN_EXPIRE_MINUTES`` or until their password changes."""
    claims = {"sub": str(user.id), "pwv": password_version(user)}
    return create_access_token(data=claims, expires_delta=timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    """The account with this email, in any letter case."""
    result = await db.execute(select(User).where(User.email == normalize_email(email)))
    return result.scalar_one_or_none()


async def active_admin_emails(db: AsyncSession) -> list[str]:
    """The email of every active administrator, to tell about new registration requests."""
    query = select(User.email).where(User.is_superuser.is_(True), User.is_active.is_(True)).order_by(User.id)
    return list((await db.execute(query)).scalars())


@functools.cache
def _stand_in_hash() -> str:
    """A hash of a password nobody knows, to check against when there is no real hash to check."""
    return get_password_hash(secrets.token_hex(16))


async def authenticate_user(db: AsyncSession, email: str, password: str) -> User | None:
    """Authenticate a user by email (in any letter case) and password.

    An unknown email and an OAuth account (which has no usable password) still pay for one password check, against
    a stand-in hash, so the time taken does not reveal whether the account exists.
    """
    user = await get_user_by_email(db, email)
    if user is None or user.oauth_provider is not None:
        verify_password(password, _stand_in_hash())
        return None
    if not verify_password(password, user.hashed_password):
        return None
    return user


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def user_from_token(token: str | None, db: AsyncSession) -> User:
    """Resolve a JWT to its user, or raise 401."""
    credentials_exception = _invalid_credentials()

    if not token:
        raise credentials_exception

    if SECRET_KEY is None:
        raise credentials_exception

    if token.startswith(TOKEN_PREFIX):  # a personal API token, not a JWT
        if (user := await user_for_token(db, token)) is None:
            raise credentials_exception
        return user

    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        subject = payload.get("sub")
        user_id = int(subject) if isinstance(subject, str) and subject.isdecimal() else None
        if user_id is None:
            raise credentials_exception
    except JWTError as e:
        raise credentials_exception from e

    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None:
        raise credentials_exception
    # Tokens issued before the password last changed are dead. (A token with no "pwv" predates this check and is
    # accepted until its 30 minutes run out.)
    version = payload.get("pwv")
    if version is not None and not hmac.compare_digest(str(version), password_version(user)):
        raise credentials_exception
    return user


async def get_current_user(
    token: str | None = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Get current authenticated user from JWT token."""
    return await user_from_token(token, db)


async def get_current_user_allow_reset(current_user: User = Depends(get_current_user)) -> User:
    """Current active user, even if they still have to change their password (used by /auth/me and change-password)."""
    if not current_user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")
    return current_user


WAITING_FOR_APPROVAL = "Your account is waiting for an administrator's approval."


async def approve_pending(db: AsyncSession, user: User) -> bool:
    """Approve an account that is waiting for approval and save it; False when it was not waiting. Sends no email."""
    if user.approval != APPROVAL_PENDING:
        return False
    user.approval = APPROVAL_APPROVED
    await db.commit()
    return True


def _require_usable(user: User) -> User:
    """The user, if their account is active and approved and not waiting to change a password (else 400 / 403)."""
    if not user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")
    if user.approval == APPROVAL_PENDING and not user.is_superuser:
        raise HTTPException(status_code=403, detail=WAITING_FOR_APPROVAL)
    if user.must_change_password:
        raise HTTPException(status_code=403, detail="Password change required")
    return user


async def get_current_active_user(current_user: User = Depends(get_current_user)) -> User:
    """Get current active user. Users who must change their password are blocked until they do."""
    return _require_usable(current_user)


async def get_current_active_user_header_or_query(
    token: str | None = Depends(oauth2_scheme),
    access_token: str | None = Query(None, description="Bearer token for <audio src> and WebSocket URLs"),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Like get_current_active_user, but a session token may also arrive as ``?access_token=`` (media elements, WebSockets).

    Personal API tokens are long-lived and URLs are logged, so they are accepted in the Authorization header only.
    """
    if not token and access_token and access_token.startswith(TOKEN_PREFIX):
        raise _invalid_credentials()
    return _require_usable(await user_from_token(token or access_token, db))


def _ticket_user(purpose: str) -> Callable[..., Awaitable[User]]:
    """A dependency for a route reached from a URL that cannot carry headers (an <audio src>, a download link, a WebSocket).

    The caller is signed in by the usual Authorization header, or else by ``?ticket=`` from ``POST /api/jobs/{id}/ticket``:
    a ticket bound to this purpose and this job's id. The login token is never read from the URL.
    """

    async def dependency(
        job_id: str,
        token: str | None = Depends(oauth2_scheme),
        ticket: str | None = Query(None, description=f"A short-lived '{purpose}' ticket for this job, instead of the header"),
        db: AsyncSession = Depends(get_db),
    ) -> User:
        if token:
            return _require_usable(await user_from_token(token, db))
        user_id = tickets.redeem(ticket, purpose, job_id) if ticket else None
        user = await db.get(User, user_id) if user_id is not None else None
        if user is None:
            raise _invalid_credentials()
        return _require_usable(user)

    dependency.__name__ = f"get_current_active_user_with_{purpose}_ticket"
    return dependency


get_clip_user = _ticket_user("clip")
get_download_user = _ticket_user("download")
get_websocket_user = _ticket_user("ws")


async def get_current_admin(current_user: User = Depends(get_current_active_user)) -> User:
    """Current active user, who must be an administrator."""
    if not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="Administrator access required")
    return current_user


# Optional authentication - doesn't raise error if no token
async def get_current_user_optional(
    token: str | None = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Get current user if authenticated, otherwise None."""
    try:
        user = await user_from_token(token, db)
    except HTTPException:
        return None
    return user if user.is_active else None
