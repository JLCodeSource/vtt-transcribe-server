"""The secret that signs the OAuth state cookie (``SESSION_SECRET``)."""

MIN_SESSION_SECRET_LENGTH = 32


def resolve_session_secret(raw: str | None, environment: str) -> str:
    """Stub: returns the value as given."""
    return raw or ""
