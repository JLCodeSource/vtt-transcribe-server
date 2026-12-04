"""Database configuration and session management."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Iterable

    # For type checkers, always import the real type
    from sqlalchemy.ext.asyncio import AsyncSession as AsyncSessionType
else:
    # At runtime, will be imported or set to Any
    AsyncSessionType = Any  # type: ignore[misc]

try:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.orm import DeclarativeBase

    # Database URL from environment or default to SQLite
    DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./vtt_transcribe.db")

    # Convert PostgreSQL URL to async version if needed
    if DATABASE_URL.startswith("postgresql://"):
        DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif DATABASE_URL.startswith("sqlite://"):
        DATABASE_URL = DATABASE_URL.replace("sqlite://", "sqlite+aiosqlite://", 1)

    # Base class for all models
    class Base(DeclarativeBase):
        """Base class for all SQLAlchemy models."""

    # Create async engine
    engine = create_async_engine(
        DATABASE_URL,
        echo=os.getenv("SQL_ECHO", "false").lower() == "true",
        future=True,
    )

    # Create async session factory
    AsyncSessionLocal = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )

    database_available = True

except ImportError:
    # Database dependencies not available
    Base = None  # type: ignore[assignment,misc]
    engine = None  # type: ignore[assignment]
    AsyncSessionLocal = None  # type: ignore[assignment]
    database_available = False


def _add_missing_columns(sync_conn: Any) -> None:
    """Tiny forward-only migration: add columns introduced after a table was first created."""
    from sqlalchemy import ClauseElement, inspect, text

    inspector = inspect(sync_conn)
    dialect = sync_conn.dialect
    for table in Base.metadata.sorted_tables:
        if table.name not in inspector.get_table_names():
            continue
        existing = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing:
                continue
            ddl = f"ALTER TABLE {table.name} ADD COLUMN {column.name} {column.type.compile(dialect=dialect)}"
            default = column.server_default.arg if column.server_default is not None else None
            if default is not None:
                rendered = str(default.compile(dialect=dialect)) if isinstance(default, ClauseElement) else f"'{default}'"
                ddl += f" DEFAULT {rendered}"
            if not column.nullable and default is not None:
                ddl += " NOT NULL"
            sync_conn.execute(text(ddl))


def _shared_ids(keyed: Iterable[tuple[Any, int]]) -> dict[Any, list[int]]:
    """The ids that share a key, for each key held by more than one id (ids in the order given)."""
    by_key: dict[Any, list[int]] = {}
    for key, user_id in keyed:
        by_key.setdefault(key, []).append(user_id)
    return {key: ids for key, ids in by_key.items() if len(ids) > 1}


class EmailCaseConflictError(RuntimeError):
    """Two accounts have emails that differ only in letter case or surrounding spaces: an operator must resolve them."""


def _fold_email_case(sync_conn: Any) -> None:
    """Store every email trimmed and lower-cased, the form sign-in compares; refuse if that would merge two accounts.

    Folding is done here in Python, the same way as at sign-in (SQLite's lower() only folds ASCII). On a clash nothing
    is changed: an operator decides which account keeps the address, because merging would hand one person's jobs to
    another.
    """
    from sqlalchemy import bindparam, inspect, text

    from vtt_server.email_address import normalize_email

    if "users" not in inspect(sync_conn).get_table_names():
        return
    accounts = [
        (user_id, email, normalize_email(email))
        for user_id, email in sync_conn.execute(text("SELECT id, email FROM users ORDER BY id")).all()
    ]
    clashes = _shared_ids((folded, user_id) for user_id, _, folded in accounts)
    if clashes:
        listed = "; ".join(f"{email}: accounts {', '.join(map(str, ids))}" for email, ids in sorted(clashes.items()))
        msg = (
            "Cannot start: these accounts' emails differ only in letter case or spaces, and the email is the login "
            f"name. Change or delete all but one of each, then start again. {listed}"
        )
        raise EmailCaseConflictError(msg)
    update = text("UPDATE users SET email = :email WHERE id = :id").bindparams(bindparam("email"), bindparam("id"))
    changed = [{"id": user_id, "email": folded} for user_id, email, folded in accounts if email != folded]
    if changed:
        sync_conn.execute(update, changed)


class OAuthSubjectConflictError(RuntimeError):
    """Two accounts are linked to the same provider account: an operator must unlink or delete one."""


def _add_oauth_subject_index(sync_conn: Any) -> None:
    """Add the unique index on (oauth_provider, oauth_subject) to a database made before it; refuse if it would clash.

    ``create_all`` makes the index with a new table but never adds one to an existing table. On a clash nothing is
    changed: an operator decides which account keeps the provider account, because choosing would lock someone out.
    """
    from sqlalchemy import inspect, text

    from vtt_server.models import OAUTH_SUBJECT_INDEX, User

    inspector = inspect(sync_conn)
    if "users" not in inspector.get_table_names() or any(
        i["name"] == OAUTH_SUBJECT_INDEX for i in inspector.get_indexes("users")
    ):
        return
    linked = sync_conn.execute(
        text("SELECT id, oauth_provider, oauth_subject FROM users WHERE oauth_subject IS NOT NULL ORDER BY id")
    ).all()
    clashes = _shared_ids(((provider, subject), user_id) for user_id, provider, subject in linked)
    if clashes:
        listed = "; ".join(
            f"{provider}: accounts {', '.join(map(str, ids))}"
            for (provider, _), ids in sorted(clashes.items(), key=lambda clash: clash[1])
        )
        msg = (
            "Cannot start: each of these groups of accounts is linked to the same sign-in provider account, and one "
            f"provider account may belong to only one user. Delete or unlink all but one of each, then start again. {listed}"
        )
        raise OAuthSubjectConflictError(msg)
    next(i for i in User.__table__.indexes if i.name == OAUTH_SUBJECT_INDEX).create(sync_conn)


def _seed_default_tier(sync_conn: Any) -> None:
    """Make sure the default tier exists (all settings NULL: it follows the platform's environment settings)."""
    from sqlalchemy import insert, select

    from vtt_server.models import DEFAULT_TIER_NAME, Tier

    if sync_conn.execute(select(Tier.id).where(Tier.name == DEFAULT_TIER_NAME)).first() is None:
        sync_conn.execute(insert(Tier).values(name=DEFAULT_TIER_NAME))


async def init_db() -> None:
    """Initialize database tables."""
    if not database_available or engine is None:
        return  # Skip if database dependencies not available

    try:
        # Import models here to ensure they're registered with Base.metadata
        from vtt_server.models import APIKey, TranscriptionJob, User  # noqa: F401

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(_add_missing_columns)
            await conn.run_sync(_seed_default_tier)
            await conn.run_sync(_fold_email_case)
            await conn.run_sync(_add_oauth_subject_index)
    except ImportError:
        # Models not available, skip initialization
        pass


async def get_db() -> AsyncGenerator[AsyncSessionType, None]:
    """Dependency for getting async database sessions."""
    if not database_available or AsyncSessionLocal is None:
        msg = "Database dependencies not available"
        raise RuntimeError(msg)

    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
