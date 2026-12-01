"""Authentication routes for user registration and login."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server import mailer
from vtt_server.access import RateLimiter, registration_open
from vtt_server.auth import (
    authenticate_user,
    get_current_user_allow_reset,
    get_password_hash,
    get_user_by_email,
    get_user_by_username,
    issue_token,
    password_problem,
    verify_password,
)
from vtt_server.database import get_db
from vtt_server.models import User

router = APIRouter(prefix="/auth", tags=["authentication"])

# Sign-in and sign-up are brute-force targets: limit attempts per client address
# (VTT_LOGIN_RATE_LIMIT / VTT_REGISTER_RATE_LIMIT per 5 minutes; 0 disables).
login_limiter = RateLimiter("VTT_LOGIN_RATE_LIMIT", 10, 300)
register_limiter = RateLimiter("VTT_REGISTER_RATE_LIMIT", 5, 300)
# ... and failed sign-ins per account, from anywhere (VTT_LOGIN_ACCOUNT_RATE_LIMIT per 15 minutes; a good sign-in clears it)
account_limiter = RateLimiter("VTT_LOGIN_ACCOUNT_RATE_LIMIT", 5, 900)


# Request/Response models
class UserCreate(BaseModel):
    """User registration request."""

    username: str
    email: EmailStr
    password: str

    @field_validator("password")
    @classmethod
    def _password_acceptable(cls, value: str) -> str:
        if problem := password_problem(value):
            raise ValueError(problem)
        return value


class UserResponse(BaseModel):
    """User response (without password)."""

    model_config = {"from_attributes": True}

    id: int
    username: str
    email: str
    is_active: bool
    is_superuser: bool
    must_change_password: bool = False


class Token(BaseModel):
    """JWT token response."""

    access_token: str
    token_type: str
    must_change_password: bool = False


class PasswordChange(BaseModel):
    """Change-password request."""

    current_password: str
    new_password: str


class TokenData(BaseModel):
    """Token payload data."""

    username: str | None = None


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(register_limiter)],
)
async def register(user_data: UserCreate, db: AsyncSession = Depends(get_db)) -> User:
    """Register a new user (unless an administrator has switched sign-ups off with VTT_ALLOW_REGISTRATION=false)."""
    if not registration_open():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registration is closed")
    # One answer for both collisions, so the response does not say which of the two exists
    existing_user = await get_user_by_username(db, user_data.username)
    existing_email = await get_user_by_email(db, user_data.email)
    if existing_user or existing_email:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Username or email is already registered")

    # Create new user
    hashed_password = get_password_hash(user_data.password)
    new_user = User(
        username=user_data.username,
        email=user_data.email,
        hashed_password=hashed_password,
        is_active=True,
        is_superuser=False,
    )

    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)
    mailer.notify_welcome(new_user.email, new_user.username)  # background; skipped when SMTP is not configured

    return new_user


@router.post("/token", response_model=Token, dependencies=[Depends(login_limiter)])
async def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: AsyncSession = Depends(get_db),
) -> Token:
    """Login with username and password to get access token."""
    account_limiter.check(form_data.username)  # unknown names count too, so a refusal says nothing about the account
    user = await authenticate_user(db, form_data.username, form_data.password)
    if not user:
        account_limiter.hit(form_data.username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    account_limiter.reset(form_data.username)
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is deactivated")

    return Token(access_token=issue_token(user), token_type="bearer", must_change_password=bool(user.must_change_password))  # noqa: S106 -- "bearer" is the OAuth token type, not a password


@router.get("/me", response_model=UserResponse)
async def read_users_me(current_user: User = Depends(get_current_user_allow_reset)) -> User:
    """Get current user information (works while a password change is pending, so the UI can prompt for it)."""
    return current_user


def confirm_password(user: User, password: str | None, wrong_detail: str) -> None:
    """Check a signed-in user's password again before a sensitive change; 400 if wrong, 429 once guesses run out.

    Wrong guesses count against the same per-account budget as the sign-in form.
    """
    account_limiter.check(user.username)
    if not (password and verify_password(password, user.hashed_password)):
        account_limiter.hit(user.username)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=wrong_detail)
    account_limiter.reset(user.username)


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
    return Token(access_token=issue_token(current_user), token_type="bearer")  # noqa: S106 -- "bearer" is the OAuth token type, not a password
