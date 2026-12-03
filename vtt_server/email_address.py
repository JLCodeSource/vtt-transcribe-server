"""The one rule for comparing emails, shared by sign-in and the start-up migration (no other imports, so both can use it)."""


def normalize_email(email: str) -> str:
    """The form an email is stored and compared in: trimmed and lower-cased, so ``Alice@X.com`` is ``alice@x.com``."""
    return email.strip().lower()
