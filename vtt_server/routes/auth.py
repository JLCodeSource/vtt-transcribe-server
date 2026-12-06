"""Authentication routes for user registration and login."""

import secrets
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.responses import JSONResponse, Response
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server import email_verification, mailer
from vtt_server.access import RateLimiter, registration_open
from vtt_server.auth import (
    admins_to_tell_of_request,
    authenticate_user,
    get_current_user_allow_reset,
    get_password_hash,
    get_user_by_email,
    issue_token,
    password_problem,
    verify_password,
)
from vtt_server.database import get_db
from vtt_server.email_address import normalize_email
from vtt_server.models import APPROVAL_PENDING, User
from vtt_server.registration_blocks import BLOCKED_DETAIL, is_blocked

router = APIRouter(prefix="/auth", tags=["authentication"])

# Sign-in and sign-up are brute-force targets: limit attempts per client address
# (VTT_LOGIN_RATE_LIMIT / VTT_REGISTER_RATE_LIMIT per 5 minutes; 0 disables).
login_limiter = RateLimiter("VTT_LOGIN_RATE_LIMIT", 10, 300)
register_limiter = RateLimiter("VTT_REGISTER_RATE_LIMIT", 5, 300)
# ... and failed sign-ins per account, from anywhere (VTT_LOGIN_ACCOUNT_RATE_LIMIT per 15 minutes; a good sign-in clears it)
account_limiter = RateLimiter("VTT_LOGIN_ACCOUNT_RATE_LIMIT", 5, 900)
# ... and verification emails per address (VTT_VERIFY_RESEND_LIMIT per hour), so resend cannot be used to flood someone
resend_limiter = RateLimiter("VTT_VERIFY_RESEND_LIMIT", 3, 3600)


def _acceptable_password(value: str) -> str:
    """Field validator shared by every request that carries a new password: refuse one that breaks the rules."""
    if problem := password_problem(value):
        raise ValueError(problem)
    return value


# Request/Response models
class UserCreate(BaseModel):
    """User registration request: the email is the login name."""

    email: EmailStr
    # Optional because, when the server emails a confirmation link, the password is chosen at confirmation instead
    password: str | None = None

    @field_validator("password")
    @classmethod
    def _password_acceptable(cls, value: str | None) -> str | None:
        return value if value is None else _acceptable_password(value)


class UserResponse(BaseModel):
    """User response (without password)."""

    model_config = {"from_attributes": True}

    id: int
    email: str
    is_active: bool
    is_superuser: bool
    must_change_password: bool = False
    approval: str
    email_verified: bool = True


class Token(BaseModel):
    """JWT token response."""

    access_token: str
    token_type: str
    must_change_password: bool = False


class EmailToken(BaseModel):
    """The token from a verification link, and the password its holder chooses for the account."""

    token: str
    password: str

    _password_acceptable = field_validator("password")(_acceptable_password)


class EmailAddress(BaseModel):
    """An address to send a new verification link to."""

    email: EmailStr


class PasswordChange(BaseModel):
    """Change-password request."""

    current_password: str
    new_password: str


async def _announce_request(background: BackgroundTasks, db: AsyncSession, user: User) -> None:
    """After the response: tell a password sign-up its request waits, and tell the administrators about it."""
    background.add_task(mailer.send_request_received, user.email, "password", await admins_to_tell_of_request(db))


async def _send_new_link(user: User, background: BackgroundTasks, db: AsyncSession) -> None:
    """Save ``user`` (new or waiting) with a fresh confirmation token, which replaces any older one, and email the link."""
    token = email_verification.issue_link_token(user)
    db.add(user)
    await db.commit()
    background.add_task(mailer.send_verification, user.email, token)


SIGN_UP_RECEIVED = "If that address can sign up, we sent it a link to confirm it and choose a password."


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    responses={202: {"description": "A link to confirm the address and choose a password was sent, if it can sign up"}},
    dependencies=[Depends(register_limiter)],
)
async def register(user_data: UserCreate, background: BackgroundTasks, db: AsyncSession = Depends(get_db)) -> User | Response:
    """Register a new user (unless an administrator has switched sign-ups off with VTT_ALLOW_REGISTRATION=false).

    When the server can email a confirmation link the answer is ``202`` with the same text for every address, and
    no password is taken here: the link-holder chooses it when confirming (see ``verify_email``), so whoever typed the
    address cannot pick the password the owner then confirms. Without email the account is created at once (``201``).
    """
    if not registration_open():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registration is closed")
    email = normalize_email(user_data.email)
    if email_verification.verification_required():
        return await _sign_up_by_link(email, background, db)
    if user_data.password is None:
        raise HTTPException(status_code=422, detail="A password is required")
    existing = await get_user_by_email(db, email)
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Email is already registered")
    if await is_blocked(db, email):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=BLOCKED_DETAIL)
    new_user = User(
        email=email,
        hashed_password=get_password_hash(user_data.password),
        is_active=True,
        is_superuser=False,
        approval=APPROVAL_PENDING,
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)
    await _announce_request(background, db, new_user)
    return new_user


async def _sign_up_by_link(email: str, background: BackgroundTasks, db: AsyncSession) -> Response:
    """Start (or restart) confirmation for ``email``; the response is the same whatever the address already is.

    A confirmed account (or an OAuth one) is left alone and mailed nothing. An unconfirmed one is kept as it is and gets
    a new link, which replaces the old one. Either way no password from the request is stored: the account's is a
    throwaway nobody knows until the link-holder sets theirs.
    """
    if await is_blocked(db, email):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=BLOCKED_DETAIL)
    existing = await get_user_by_email(db, email)
    if existing is None or email_verification.is_unclaimed(existing):
        if existing is not None:
            resend_limiter.check(email)  # a sign-up for an address waiting on its link counts as a resend
            resend_limiter.hit(email)
        user = existing or User(
            email=email,
            hashed_password=get_password_hash(secrets.token_urlsafe(32)),
            is_active=True,
            is_superuser=False,
            approval=APPROVAL_PENDING,
        )
        await _send_new_link(user, background, db)
    return JSONResponse({"detail": SIGN_UP_RECEIVED}, status_code=status.HTTP_202_ACCEPTED)


def _bearer(user: User) -> Token:
    """A fresh access token for ``user``, saying whether they still have to change their password."""
    return Token(access_token=issue_token(user), token_type="bearer", must_change_password=bool(user.must_change_password))  # noqa: S106 -- "bearer" is the OAuth token type, not a password


@router.post("/token", response_model=Token, dependencies=[Depends(login_limiter)])
async def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: AsyncSession = Depends(get_db),
) -> Token:
    """Sign in with email and password (the OAuth2 form's ``username`` field carries the email) to get a token."""
    email = normalize_email(form_data.username)
    account_limiter.check(email)  # unknown emails count too, so a refusal says nothing about the account
    user = await authenticate_user(db, email, form_data.password)
    if not user:
        account_limiter.hit(email)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    account_limiter.reset(email)
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is deactivated")
    if not user.email_verified:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=email_verification.CHECK_YOUR_EMAIL)

    return _bearer(user)


@router.post("/verify-email", response_model=UserResponse)
async def verify_email(data: EmailToken, background: BackgroundTasks, db: AsyncSession = Depends(get_db)) -> User:
    """Confirm an email address with the token from its link and set the account's password (single use; 400 when bad).

    The password comes from the person confirming, never from sign-up, so nobody else's choice survives confirmation.
    """
    user = await email_verification.confirm_token(db, data.token, data.password)
    if user is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=email_verification.BAD_LINK)
    if user.approval == APPROVAL_PENDING:
        await _announce_request(background, db, user)
    return user


@router.post("/resend-verification", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(register_limiter)])
async def resend_verification(
    data: EmailAddress, background: BackgroundTasks, db: AsyncSession = Depends(get_db)
) -> dict[str, str]:
    """Send a new verification link to an unverified password account. The answer is the same for every address.

    The old link stops working. Attempts are counted per address, known or not, so a refusal reveals nothing.
    """
    email = normalize_email(data.email)
    resend_limiter.check(email)
    resend_limiter.hit(email)
    user = await get_user_by_email(db, email)
    if user is not None and email_verification.is_unclaimed(user) and email_verification.verification_required():
        await _send_new_link(user, background, db)
    return {"detail": "If that address has an account waiting to be confirmed, we sent it a new link."}


@router.get("/me", response_model=UserResponse)
async def read_users_me(current_user: User = Depends(get_current_user_allow_reset)) -> User:
    """Get current user information (works while a password change is pending, so the UI can prompt for it)."""
    return current_user


def confirm_password(user: User, password: str | None, wrong_detail: str) -> None:
    """Check a signed-in user's password again before a sensitive change; 400 if wrong, 429 once guesses run out.

    Wrong guesses count against the same per-account budget as the sign-in form.
    """
    account_limiter.check(user.email)
    if not (password and verify_password(password, user.hashed_password)):
        account_limiter.hit(user.email)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=wrong_detail)
    account_limiter.reset(user.email)


@router.post("/change-password", response_model=Token)
async def change_password(
    data: PasswordChange,
    current_user: User = Depends(get_current_user_allow_reset),
    db: AsyncSession = Depends(get_db),
) -> Token:
    """Change your own password. Clears a pending administrator-forced reset.

    Every token issued before the change stops working, so the response carries a new one for the caller to keep using.
    """
    if current_user.oauth_provider is not None:
        raise HTTPException(status_code=400, detail="Password sign-in is not available for this account")
    confirm_password(current_user, data.current_password, "Current password is incorrect")
    if problem := password_problem(data.new_password):
        raise HTTPException(status_code=400, detail=problem)
    if data.new_password == data.current_password:
        raise HTTPException(status_code=400, detail="New password must differ from the current one")
    current_user.hashed_password = get_password_hash(data.new_password)
    current_user.must_change_password = False
    db.add(current_user)
    await db.commit()
    return _bearer(current_user)
