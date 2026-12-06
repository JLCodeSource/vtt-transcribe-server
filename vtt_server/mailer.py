"""Outgoing email: the sign-up confirmation link, account notices and "your job is ready" notices.

Configured from the environment: ``SMTP_HOST`` (required to send anything), ``SMTP_PORT`` (587), ``SMTP_USER``,
``SMTP_PASSWORD``, ``SMTP_FROM`` (defaults to ``SMTP_USER``), ``SMTP_STARTTLS`` (true; port 465 uses implicit TLS instead) and
``VTT_PUBLIC_URL`` (base URL for links in messages). Without ``SMTP_HOST`` every send is skipped with a log line and
nothing fails. Sending happens off the request path, in a thread, and failures are logged, never raised.

Caps: ``VTT_MAIL_RECIPIENT_RATE_LIMIT`` (5 an hour per recipient) and ``VTT_MAIL_RATE_LIMIT`` (200 an hour overall; 0 disables
either). A message over a cap is dropped, so a sign-up with someone else's address cannot be used to flood them.

Password sign-ups get a confirmation link (see ``email_verification``); without SMTP there is nothing to send it with.
"""

import asyncio
import html
import logging
import os
import smtplib
import ssl
from collections.abc import Callable
from contextlib import AbstractContextManager
from email.message import EmailMessage
from typing import Any

from vtt_server.access import RateLimiter
from vtt_server.email_address import normalize_email

logger = logging.getLogger(__name__)

_tasks: set[asyncio.Task[Any]] = set()

CONFIRM_SUBJECT = "Confirm your VTT Transcribe email address"

# Caps against using the server to spam a third party (sign-up takes any address): per recipient, and overall.
mail_recipient_limiter = RateLimiter("VTT_MAIL_RECIPIENT_RATE_LIMIT", 5, 3600)
mail_total_limiter = RateLimiter("VTT_MAIL_RATE_LIMIT", 200, 3600)


def _truthy(value: str | None, *, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def smtp_settings() -> dict[str, Any] | None:
    """SMTP settings from the environment, or ``None`` when email is not configured."""
    host = (os.getenv("SMTP_HOST") or "").strip()
    if not host:
        return None
    try:
        port = int(os.getenv("SMTP_PORT") or 587)
    except ValueError:
        port = 587
    user = os.getenv("SMTP_USER") or None
    return {
        "host": host,
        "port": port,
        "user": user,
        "password": os.getenv("SMTP_PASSWORD") or None,
        "sender": os.getenv("SMTP_FROM") or user or "vtt-transcribe@localhost",
        "starttls": _truthy(os.getenv("SMTP_STARTTLS"), default=True),
    }


def email_configured() -> bool:
    return smtp_settings() is not None


def public_url() -> str:
    return (os.getenv("VTT_PUBLIC_URL") or "").strip().rstrip("/")


def _smtp_connect(settings: dict[str, Any]) -> AbstractContextManager[Any]:
    """The real transport; tests replace :data:`transport_factory` with a fake (no network)."""
    if settings["port"] == 465:
        return smtplib.SMTP_SSL(settings["host"], settings["port"], timeout=15, context=ssl.create_default_context())
    return smtplib.SMTP(settings["host"], settings["port"], timeout=15)


transport_factory: Callable[[dict[str, Any]], AbstractContextManager[Any]] = _smtp_connect


def _clean(value: str) -> str:
    """Header values must be one line."""
    return " ".join(value.split())


def build_message(settings: dict[str, Any], to: str, subject: str, text: str, html_body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = _clean(settings["sender"])
    msg["To"] = _clean(to)
    msg["Subject"] = _clean(subject)
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
    return msg


def send_email_sync(to: str, subject: str, text: str, html_body: str) -> bool:
    """Send one message now (blocking). Returns False when skipped or failed; never raises."""
    settings = smtp_settings()
    if settings is None:
        logger.info("Email skipped: SMTP is not configured", extra={"subject": subject})
        return False
    if not (mail_recipient_limiter.allow(normalize_email(to)) and mail_total_limiter.allow("all")):
        logger.warning("Email skipped: rate limit reached", extra={"subject": subject})
        return False
    try:
        msg = build_message(settings, to, subject, text, html_body)
        with transport_factory(settings) as smtp:
            if settings["starttls"] and settings["port"] != 465:
                smtp.starttls(context=ssl.create_default_context())
            if settings["user"] and settings["password"]:
                smtp.login(settings["user"], settings["password"])
            smtp.send_message(msg)
    except Exception:
        logger.exception("Email could not be sent", extra={"subject": subject})
        return False
    return True


async def send_email(to: str, subject: str, text: str, html_body: str) -> bool:
    return await asyncio.to_thread(send_email_sync, to, subject, text, html_body)


def _spawn(coro: Any) -> None:
    """Run a coroutine in the background (strong reference kept until done). Outside a loop: skipped."""
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _link(path: str = "") -> str:
    base = public_url()
    return f"{base}/{path}" if base else ""


def _add_link(text: str, body: str, label: str, path: str = "") -> tuple[str, str]:
    """``text`` and ``body`` with a "label: url" paragraph added, when ``VTT_PUBLIC_URL`` gives a url to link to."""
    link = _link(path)
    if not link:
        return text, body
    return f"{text}\n\n{label}: {link}", f'{body}<p><a href="{html.escape(link)}">{html.escape(label)}</a></p>'


def verification_message(token: str) -> tuple[str, str, str]:
    """(subject, plain text, html) with the link that confirms the address of someone who just signed up.

    Without ``VTT_PUBLIC_URL`` there is no link to build, so the message carries the bare token instead.
    """
    lead = "Please confirm this email address and choose your password to finish signing up for VTT Transcribe."
    text, body = _add_link(f"Hello,\n\n{lead}", f"<p>Hello,</p><p>{lead}</p>", "Confirm my email", f"#verify-email={token}")
    if not public_url():
        text, body = f"{text}\n\nConfirmation code: {token}", f"{body}<p>Confirmation code: {html.escape(token)}</p>"
    tail = "The link works once and stops working after a while. If this was not you, ignore this message."
    return CONFIRM_SUBJECT, f"{text}\n\n{tail}", f"{body}<p>{tail}</p>"


def waiting_message() -> tuple[str, str, str]:
    """(subject, plain text, html) telling someone who just signed up that an administrator must approve them."""
    text = (
        "Hello,\n\nWe have your request for a VTT Transcribe account. An administrator will review it, and we will "
        "email you when your account is ready.\n\nIf this was not you, you can ignore this message."
    )
    body = (
        "<p>Hello,</p><p>We have your request for a VTT Transcribe account. An administrator will review it, and we "
        "will email you when your account is ready.</p><p>If this was not you, you can ignore this message.</p>"
    )
    return "Your VTT Transcribe account request is waiting", text, body


def new_request_message(email: str, provider: str) -> tuple[str, str, str]:
    """(subject, plain text, html) telling an administrator that ``email`` asked for an account."""
    lead = f"{email} asked for a VTT Transcribe account (signed up with {provider})."
    text, body = _add_link(
        f"Hello,\n\n{lead} Approve, reject or block the request on the Admin page.",
        f"<p>Hello,</p><p>{html.escape(lead)} Approve, reject or block the request on the Admin page.</p>",
        "Open VTT Transcribe",
    )
    return "New VTT Transcribe account request", text, body


def approved_message() -> tuple[str, str, str]:
    """(subject, plain text, html) telling a user an administrator approved their account."""
    text, body = _add_link(
        "Hello,\n\nAn administrator has approved your VTT Transcribe account. You can use it now.",
        "<p>Hello,</p><p>An administrator has approved your VTT Transcribe account. You can use it now.</p>",
        "Sign in",
    )
    return "Your VTT Transcribe account is ready", text, body


def declined_message() -> tuple[str, str, str]:
    """(subject, plain text, html): the short notice that a registration request was turned down."""
    text = "Hello,\n\nAn administrator has declined your request for a VTT Transcribe account."
    body = "<p>Hello,</p><p>An administrator has declined your request for a VTT Transcribe account.</p>"
    return "Your VTT Transcribe account request", text, body


def job_message(job: dict[str, Any]) -> tuple[str, str, str]:
    name = job.get("filename") or "your file"
    if job.get("status") == "completed":
        subject = f"Your transcript is ready: {name}"
        lead = f"Your transcript for {name} is ready."
    else:
        subject = f"Transcription failed: {name}"
        lead = f"Your job for {name} did not finish: {job.get('error') or 'unknown error'}."
    text = f"Hello,\n\n{lead}"
    body = f"<p>Hello,</p><p>{html.escape(lead)}</p>"
    if job.get("job_id"):
        text, body = _add_link(text, body, "Open the job", f"?job={job['job_id']}")
    if job.get("expires_at"):
        text += f"\n\nIt will be deleted on {job['expires_at'][:10]}."
        body += f"<p>It will be deleted on {html.escape(job['expires_at'][:10])}.</p>"
    return subject, text, body


async def send_request_received(email: str, provider: str, admin_emails: list[str]) -> None:
    """Tell the person signing up that they wait for approval, and each administrator that a request came in."""
    await send_email(email, *waiting_message())
    notice = new_request_message(email, provider)
    for admin in admin_emails:
        await send_email(admin, *notice)


async def send_verification(email: str, token: str) -> bool:
    """Email ``email`` the link that confirms the address (skipped when SMTP is not configured)."""
    return await send_email(email, *verification_message(token))


async def send_approved(email: str) -> bool:
    """Tell ``email`` their account was approved (skipped when SMTP is not configured)."""
    return await send_email(email, *approved_message())


async def send_declined(email: str) -> bool:
    """Tell ``email`` their registration request was declined (skipped when SMTP is not configured)."""
    return await send_email(email, *declined_message())


def notify_job_finished(job: dict[str, Any]) -> None:
    """Fire-and-forget "job finished" email to the owner, unless they opted out. Never raises."""
    if not email_configured():
        logger.info("Job email skipped: SMTP is not configured", extra={"job_id": job.get("job_id")})
        return
    _spawn(_notify_job(dict(job)))


async def _notify_job(job: dict[str, Any]) -> None:
    try:
        from sqlalchemy import select

        from vtt_server.jobstore import store
        from vtt_server.models import User

        factory = store.factory()
        if factory is None or job.get("user_id") is None:
            return
        async with factory() as db:
            user = (await db.execute(select(User).where(User.id == job["user_id"]))).scalar_one_or_none()
        if user is None or not user.notify_job_ready or not user.email:
            return
        subject, text, body = job_message(job)
        await send_email(user.email, subject, text, body)
    except Exception:
        logger.exception("Job email failed", extra={"job_id": job.get("job_id")})
