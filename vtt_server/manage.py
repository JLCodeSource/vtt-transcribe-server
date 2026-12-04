"""Command-line admin helpers.

python -m vtt_server.manage promote EMAIL     # grant administrator rights
python -m vtt_server.manage demote EMAIL
python -m vtt_server.manage list              # id, email, flags (admin, inactive, pending)
python -m vtt_server.manage approve EMAIL     # approve a waiting sign-up (no email is sent)
"""

import argparse
import asyncio
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vtt_server.admins import is_last_active_admin
from vtt_server.auth import approve_pending, get_user_by_email
from vtt_server.database import AsyncSessionLocal, init_db
from vtt_server.models import APPROVAL_APPROVED, APPROVAL_PENDING, User


def _flags(user: User) -> list[str]:
    """The words ``list`` prints for an account: admin, inactive, pending (in that order)."""
    flags = {
        "admin": user.is_superuser,
        "inactive": not user.is_active,
        "pending": user.approval == APPROVAL_PENDING,
    }
    return [name for name, on in flags.items() if on]


async def _set_admin(db: AsyncSession, user: User, *, admin: bool) -> int:
    """Grant or revoke administrator rights, refusing to demote the last active administrator."""
    if not admin and await is_last_active_admin(db, user):
        print(f"Cannot demote the last active administrator: {user.email}", file=sys.stderr)
        return 1
    user.is_superuser = admin
    if admin:
        user.approval = APPROVAL_APPROVED  # administrators are always approved
    await db.commit()
    print(f"{user.email}: administrator = {admin}")
    return 0


async def _run(args: argparse.Namespace) -> int:
    await init_db()
    async with AsyncSessionLocal() as db:
        if args.command == "list":
            for user in (await db.execute(select(User).order_by(User.id))).scalars():
                print(f"{user.id}\t{user.email}\t{' '.join(_flags(user))}")
            return 0
        user = await get_user_by_email(db, args.email)
        if user is None:
            print(f"No such user: {args.email}", file=sys.stderr)
            return 1
        if args.command == "approve":
            if not await approve_pending(db, user):
                print(f"No pending request for {user.email}", file=sys.stderr)
                return 1
            print(f"{user.email}: approved")
            return 0
        return await _set_admin(db, user, admin=args.command == "promote")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vtt_server.manage")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("promote", "demote", "approve"):
        sub.add_parser(name).add_argument("email")
    sub.add_parser("list")
    return asyncio.run(_run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
