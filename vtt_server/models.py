"""Database models for user management and job history."""

import secrets
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, Index, Integer, String, Text, false, func, text, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from vtt_server.database import Base

# Account approval: sign-ups wait as "pending" until an administrator approves them. Accounts made before approvals
# existed, and every administrator, count as "approved".
APPROVAL_PENDING = "pending"
APPROVAL_APPROVED = "approved"

# Tiers: named plans giving a storage allowance and an output retention. Every user is on one (default: below).
DEFAULT_TIER_NAME = "basic"

OAUTH_SUBJECT_INDEX = "uq_users_oauth_provider_subject"


def _unused_login_name() -> str:
    """A unique, meaningless value for the retired ``username`` column (see ``User.legacy_username``)."""
    return secrets.token_hex(16)


class Tier(Base):
    """A named plan: how much audio a user may keep stored and how long their outputs are kept.

    A NULL value means "the platform's setting": ``storage_bytes`` follows ``VTT_USER_STORAGE_QUOTA_BYTES`` (0 is an
    explicit "no limit") and the retention follows ``VTT_DEFAULT_RETENTION_DAYS``. ``buffer_bytes`` is the size of the
    rolling upload buffer (NULL until that feature reads it).
    """

    __tablename__ = "tiers"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(50), unique=True, index=True, nullable=False)
    storage_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    retention_mode: Mapped[str | None] = mapped_column(String(10), nullable=True)  # "keep" | "delete" | "hold"
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    buffer_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    def __repr__(self) -> str:
        return f"<Tier(id={self.id}, name={self.name})>"


class User(Base):
    """User account model."""

    __tablename__ = "users"
    # One provider account links to one user. Accounts with no subject yet (password accounts, legacy OAuth rows) are exempt.
    __table_args__ = (
        Index(
            OAUTH_SUBJECT_INDEX,
            "oauth_provider",
            "oauth_subject",
            unique=True,
            sqlite_where=text("oauth_subject IS NOT NULL"),
            postgresql_where=text("oauth_subject IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    # Retired: the email is the only login name. Databases made before 0.4 have this column NOT NULL UNIQUE and the
    # start-up migration only adds columns, so every new row still gets a unique placeholder. Never shown or looked up.
    legacy_username: Mapped[str] = mapped_column(
        "username", String(100), unique=True, index=True, nullable=False, default=_unused_login_name
    )
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    is_superuser: Mapped[bool] = mapped_column(default=False, nullable=False)
    must_change_password: Mapped[bool] = mapped_column(default=False, nullable=False, server_default=false())
    approval: Mapped[str] = mapped_column(
        String(10), default=APPROVAL_APPROVED, nullable=False, server_default=APPROVAL_APPROVED
    )
    # Whether the account's owner proved they can read mail sent to ``email``. Accounts made before verification existed,
    # and OAuth accounts (whose provider vouched for the email), count as verified.
    email_verified: Mapped[bool] = mapped_column(default=True, nullable=False, server_default=true())
    # A pending verification link: only the SHA-256 of the token is stored, and the link stops working at ``expires_at``.
    verification_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verification_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Retention default for this user's jobs: "keep" | "delete" | "hold" (+ days). NULL means the platform default.
    retention_mode: Mapped[str | None] = mapped_column(String(10), nullable=True)
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The user's tier, by name. Every account has one; new accounts get the default tier. Tiers are never renamed.
    tier_name: Mapped[str] = mapped_column(
        ForeignKey("tiers.name"), default=DEFAULT_TIER_NAME, nullable=False, server_default=DEFAULT_TIER_NAME
    )
    # Set by an administrator; beats the user's own choices and the tier. NULL means no override.
    override_retention_mode: Mapped[str | None] = mapped_column(String(10), nullable=True)
    override_retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notify_job_ready: Mapped[bool] = mapped_column(default=True, nullable=False, server_default=true())
    default_options: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: preferred engine / diarize / language
    oauth_provider: Mapped[str | None] = mapped_column(String(50), nullable=True)  # 'google', 'github', 'microsoft', or None
    oauth_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)  # the provider's stable id for this user
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    # Relationships
    tier: Mapped[Tier | None] = relationship("Tier", lazy="selectin")  # None only if the default tier row is missing
    api_keys: Mapped[list["APIKey"]] = relationship("APIKey", back_populates="user", cascade="all, delete-orphan")
    jobs: Mapped[list["TranscriptionJob"]] = relationship(
        "TranscriptionJob", back_populates="user", cascade="all, delete-orphan"
    )
    personal_tokens: Mapped[list["PersonalAccessToken"]] = relationship(cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<User(id={self.id}, email={self.email})>"


class APIKey(Base):
    """User API keys for external services (OpenAI, HuggingFace)."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    service: Mapped[str] = mapped_column(String(50), nullable=False)  # 'openai', 'huggingface'
    encrypted_key: Mapped[str] = mapped_column(String(500), nullable=False)
    key_name: Mapped[str | None] = mapped_column(String(100), nullable=True)  # User-friendly name
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="api_keys")

    def __repr__(self) -> str:
        return f"<APIKey(id={self.id}, user_id={self.user_id}, service={self.service})>"


class PersonalAccessToken(Base):
    """A long-lived bearer token a user makes for a program (for example the MCP server) to act as them.

    Only the SHA-256 of the token is stored (the token is 256 random bits, so a fast hash is enough), and the token
    itself is shown once, when it is made. Deleting the row revokes it.
    """

    __tablename__ = "personal_access_tokens"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)  # the first characters, to tell tokens apart in a list
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # None: never expires

    def __repr__(self) -> str:
        return f"<PersonalAccessToken(id={self.id}, user_id={self.user_id}, prefix={self.prefix})>"


MAX_FILENAME_LENGTH = 255  # uploads with longer names are refused (PostgreSQL enforces the width, SQLite does not)


class TranscriptionJob(Base):
    """Transcription job history and results."""

    __tablename__ = "transcription_jobs"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    job_id: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String(MAX_FILENAME_LENGTH), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )  # pending (queued), processing, completed, failed, cancelled
    step: Mapped[str | None] = mapped_column(String(20), nullable=True)  # queued, transcribing, diarizing, ...
    progress: Mapped[float | None] = mapped_column(Float, nullable=True)  # 0..1 overall
    retention_mode: Mapped[str | None] = mapped_column(String(10), nullable=True)
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    downloaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    options: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: engine, diarize, num_speakers, translate_to
    state: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: result, segments, speaker names, audio path
    secret: Mapped[str | None] = mapped_column(Text, nullable=True)  # encrypted per-job API key; cleared when the job ends
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    detected_language: Mapped[str | None] = mapped_column(String(10), nullable=True)
    translated_to: Mapped[str | None] = mapped_column(String(10), nullable=True)
    with_diarization: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="jobs")

    def __repr__(self) -> str:
        return f"<TranscriptionJob(id={self.id}, job_id={self.job_id}, status={self.status})>"


class BlockedRegistration(Base):
    """An email and/or OAuth identity an administrator blocked: sign-ups with either are refused."""

    __tablename__ = "blocked_registrations"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)  # folded, as sign-in compares
    oauth_provider: Mapped[str | None] = mapped_column(String(50), nullable=True)
    oauth_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    def __repr__(self) -> str:
        return f"<BlockedRegistration(id={self.id}, email={self.email}, oauth_provider={self.oauth_provider})>"
