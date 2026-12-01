"""OAuth provider authentication routes."""

import logging
import os
import secrets
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import RedirectResponse

from vtt_server.access import RateLimiter
from vtt_server.auth import (
    get_password_hash,
    get_user_by_email,
    get_user_by_username,
    issue_token,
)
from vtt_server.database import get_db
from vtt_server.models import User

router = APIRouter(prefix="/oauth", tags=["oauth"])
oauth_limiter = RateLimiter("VTT_OAUTH_RATE_LIMIT", 30, 300)  # per client address, shared by login and callback
logger = logging.getLogger(__name__)

# Initialize OAuth
oauth = OAuth()

# Configure OAuth providers
FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:3000")


# Validate FRONTEND_URL
def validate_frontend_url(url: str) -> bool:
    """Validate that FRONTEND_URL is a properly formatted URL."""
    try:
        result = urlparse(url)
        return all([result.scheme, result.netloc])
    except Exception:
        return False


if not validate_frontend_url(FRONTEND_URL):
    logger.warning("FRONTEND_URL '%s' is not a valid URL format", FRONTEND_URL)

# Google OAuth
if os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET"):
    oauth.register(
        name="google",
        client_id=os.getenv("GOOGLE_CLIENT_ID"),
        client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )

# GitHub OAuth
if os.getenv("GITHUB_CLIENT_ID") and os.getenv("GITHUB_CLIENT_SECRET"):
    oauth.register(
        name="github",
        client_id=os.getenv("GITHUB_CLIENT_ID"),
        client_secret=os.getenv("GITHUB_CLIENT_SECRET"),
        authorize_url="https://github.com/login/oauth/authorize",
        authorize_params=None,
        access_token_url="https://github.com/login/oauth/access_token",  # noqa: S106 -- URL, not a secret
        access_token_params=None,
        client_kwargs={"scope": "user:email"},
    )

# Microsoft OAuth
if os.getenv("MICROSOFT_CLIENT_ID") and os.getenv("MICROSOFT_CLIENT_SECRET"):
    oauth.register(
        name="microsoft",
        client_id=os.getenv("MICROSOFT_CLIENT_ID"),
        client_secret=os.getenv("MICROSOFT_CLIENT_SECRET"),
        server_metadata_url="https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )


@router.get("/providers")
async def get_providers() -> dict[str, list[str]]:
    """Get list of enabled OAuth providers (only those with both CLIENT_ID and CLIENT_SECRET)."""
    providers = []
    if os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET"):
        providers.append("google")
    if os.getenv("GITHUB_CLIENT_ID") and os.getenv("GITHUB_CLIENT_SECRET"):
        providers.append("github")
    if os.getenv("MICROSOFT_CLIENT_ID") and os.getenv("MICROSOFT_CLIENT_SECRET"):
        providers.append("microsoft")
    return {"providers": providers}


@router.get("/login/{provider}", dependencies=[Depends(oauth_limiter)])
async def oauth_login(provider: str, request: Request) -> RedirectResponse:
    """Initiate OAuth login with provider."""
    if provider not in ["google", "github", "microsoft"]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid provider")

    client = oauth.create_client(provider)
    if not client:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"{provider} OAuth not configured",
        )

    redirect_uri = request.url_for("oauth_callback", provider=provider)
    return await client.authorize_redirect(request, str(redirect_uri))  # type: ignore[no-any-return]


@dataclass(frozen=True)
class OAuthIdentity:
    """Who a provider says is signing in: a stable ``subject`` plus an ``email`` that is only a contact address.

    ``email_trusted`` says whether the provider vouches for the email (Microsoft does not, see nOAuth).
    """

    subject: str
    email: str | None
    email_trusted: bool


def identity_from_google(token: dict[str, object]) -> OAuthIdentity | None:
    """The identity in a Google token (``sub``, and the email only when Google marks it verified)."""
    user_info = token.get("userinfo")
    if not isinstance(user_info, dict):
        return None
    sub, email = user_info.get("sub"), user_info.get("email")
    if not isinstance(sub, str):
        return None
    trusted_email = email if isinstance(email, str) and user_info.get("email_verified") is True else None
    return OAuthIdentity(sub, trusted_email, email_trusted=True)


async def identity_from_github(client: object, token: dict[str, object]) -> OAuthIdentity | None:
    """The identity GitHub reports (its numeric user id, and the verified email)."""
    try:
        user_response = await client.get("https://api.github.com/user", token=token)  # type: ignore
        if user_response.status_code not in (200, 201):
            logger.warning("GitHub user API returned status %s", user_response.status_code)
            return None
        user_data = user_response.json()
        if not isinstance(user_data, dict) or not isinstance(user_data.get("id"), int):
            logger.warning("GitHub user API returned no user id")
            return None
        email = await _github_email(client, token, user_data)
        return OAuthIdentity(str(user_data["id"]), email, email_trusted=True)
    except httpx.HTTPError as e:
        logger.error("HTTP error fetching GitHub user info: %s", e)
        return None
    except Exception as e:
        logger.error("Unexpected error fetching GitHub user info: %s", e)
        return None


async def _github_email(client: object, token: dict[str, object], user_data: dict[str, object]) -> str | None:
    """The public email, else the verified primary one from the emails endpoint."""
    email = user_data.get("email")
    if not email:
        emails_response = await client.get("https://api.github.com/user/emails", token=token)  # type: ignore
        if emails_response.status_code not in (200, 201):
            logger.warning("GitHub emails API returned status %s", emails_response.status_code)
            return None
        emails = emails_response.json()
        if not isinstance(emails, list):
            logger.warning("GitHub emails API returned non-list response")
            return None
        primary = next(
            (e for e in emails if isinstance(e, dict) and e.get("primary") and e.get("verified") is True),
            None,
        )
        email = primary.get("email") if primary else None
    return email if isinstance(email, str) else None


def identity_from_microsoft(token: dict[str, object]) -> OAuthIdentity | None:
    """The identity in a Microsoft token (tenant ``tid`` plus object id ``oid``; the email is never trusted)."""
    user_info = token.get("userinfo")
    if not isinstance(user_info, dict):
        return None
    oid, tid = user_info.get("oid"), user_info.get("tid")
    if not isinstance(oid, str) or not isinstance(tid, str) or not oid or not tid:
        return None
    email = user_info.get("email")
    return OAuthIdentity(f"{tid}:{oid}", email if isinstance(email, str) else None, email_trusted=False)


async def generate_unique_username(
    db: AsyncSession,
    base_username: str,
    provider: str,
    max_attempts: int = 100,
) -> str | None:
    """
    Generate a unique username with format oauth-{provider}-{base}.

    Returns None if unable to generate unique username after max_attempts.
    """
    # Use OAuth-specific prefix to avoid confusion with regular users
    username = f"oauth-{provider}-{base_username}"

    for _ in range(max_attempts):
        existing_user = await get_user_by_username(db, username)
        if not existing_user:
            return username
        # Add random suffix for uniqueness
        username = f"oauth-{provider}-{base_username}-{secrets.token_hex(4)}"

    logger.error("Failed to generate unique username after %s attempts", max_attempts)
    return None


async def _user_by_subject(db: AsyncSession, provider: str, subject: str) -> User | None:
    result = await db.execute(select(User).where(User.oauth_provider == provider, User.oauth_subject == subject))
    return result.scalar_one_or_none()


async def get_or_create_oauth_user(
    db: AsyncSession,
    identity: OAuthIdentity,
    provider: str,
) -> User | None:
    """
    Find the account for a provider identity, linking or creating it as needed.

    Accounts are keyed on provider + subject. An email is only a contact address: it may link a legacy account
    (one with no subject yet) when the provider vouches for it, and it never reaches an account bound to another subject.
    """
    user = await _user_by_subject(db, provider, identity.subject)
    if user:
        return user

    if not identity.email:
        return None
    existing = await get_user_by_email(db, identity.email)
    if existing:
        # Only a legacy row from this provider, and only on an email the provider verified, may be claimed
        legacy = existing.oauth_provider == provider and existing.oauth_subject is None
        if not (legacy and identity.email_trusted):
            logger.warning("Refused OAuth login via %s for %s: subject does not match", provider, identity.email)
            return None
        existing.oauth_subject = identity.subject
        await db.commit()
        await db.refresh(existing)
        return existing

    # Create new OAuth user
    local_part = identity.email.split("@", 1)[0]
    username = await generate_unique_username(db, local_part, provider)

    if not username:
        logger.error("Could not generate unique username for %s", identity.email)
        return None

    user = User(
        username=username,
        email=identity.email,
        # Random password for OAuth users (they can ONLY log in via OAuth)
        # Password-based login is intentionally disabled for OAuth users
        hashed_password=get_password_hash(secrets.token_hex(32)),
        is_active=True,
        is_superuser=False,
        oauth_provider=provider,
        oauth_subject=identity.subject,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


# User-friendly error messages
ERROR_MESSAGES = {
    "oauth_failed": ("Authentication failed. Please try again or use a different login method."),
    "no_email": (
        "We couldn't retrieve your email address. Please ensure your email is visible in your provider settings and try again."
    ),
    "invalid_provider": ("Invalid authentication provider. Please use one of the supported providers."),
    "username_unavailable": ("Unable to create your account. Please contact support for assistance."),
    "account_disabled": "This account has been deactivated. Please contact an administrator.",
    "account_mismatch": (
        "This email is already registered with a different login method. Please use your original login method."
    ),
}


async def _provider_identity(provider: str, client: object, token: dict[str, object]) -> OAuthIdentity | None:
    """Who the provider says is signing in, or None when it gives no stable subject."""
    if provider == "github":
        return await identity_from_github(client, token)
    if provider == "microsoft":
        return identity_from_microsoft(token)
    return identity_from_google(token)


@router.get("/callback/{provider}", dependencies=[Depends(oauth_limiter)])
async def oauth_callback(
    provider: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Handle OAuth callback from provider."""
    if provider not in ["google", "github", "microsoft"]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid provider")

    client = oauth.create_client(provider)
    if not client:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"{provider} OAuth not configured",
        )

    # Authorize access token with specific error handling
    try:
        token = await client.authorize_access_token(request)
    except OAuthError as e:
        logger.error("OAuth authorization error for %s: %s - %s", provider, e.error, e.description)
        return RedirectResponse(url=f"{FRONTEND_URL}#error=oauth_failed")
    except Exception as e:
        logger.error("Unexpected error during OAuth authorization for %s: %s", provider, e)
        return RedirectResponse(url=f"{FRONTEND_URL}#error=oauth_failed")

    identity = await _provider_identity(provider, client, token)
    if not identity:
        return RedirectResponse(url=f"{FRONTEND_URL}#error=oauth_failed")

    user = await get_or_create_oauth_user(db, identity, provider)

    if not user:
        # No account for this subject, and the email is missing or belongs to someone else
        error = "account_mismatch" if identity.email else "no_email"
        return RedirectResponse(url=f"{FRONTEND_URL}#error={error}")

    if not user.is_active:
        return RedirectResponse(url=f"{FRONTEND_URL}#error=account_disabled")

    # Create JWT token
    access_token = issue_token(user)

    # Redirect to frontend with token in URL fragment (more secure than query params)
    return RedirectResponse(url=f"{FRONTEND_URL}#token={access_token}&username={user.username}")
