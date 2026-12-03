"""Command-line admin helpers.

python -m vtt_server.manage promote EMAIL     # grant administrator rights
python -m vtt_server.manage demote EMAIL
python -m vtt_server.manage list
"""

import argparse
import asyncio
import sys

from sqlalchemy import select

from vtt_server.auth import get_user_by_email
from vtt_server.database import AsyncSessionLocal, init_db
from vtt_server.models import APPROVAL_APPROVED, APPROVAL_PENDING, User


async def _run(args: argparse.Namespace) -> int:
    await init_db()
    async with AsyncSessionLocal() as db:
        if args.command == "list":
            for user in (await db.execute(select(User).order_by(User.id))).scalars():
                flags = ("admin " if user.is_superuser else "") + ("" if user.is_active else "inactive ")
                flags += "pending " if user.approval == APPROVAL_PENDING else ""
                print(f"{user.id}\t{user.email}\t{flags.strip()}")
            return 0
        user = await get_user_by_email(db, args.email)
        if user is None:
            print(f"No such user: {args.email}", file=sys.stderr)
            return 1
        user.is_superuser = args.command == "promote"
        if user.is_superuser:
            user.approval = APPROVAL_APPROVED  # administrators are always approved
        await db.commit()
        print(f"{user.email}: administrator = {user.is_superuser}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vtt_server.manage")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("promote", "demote"):
        sub.add_parser(name).add_argument("email")
    sub.add_parser("list")
    return asyncio.run(_run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
