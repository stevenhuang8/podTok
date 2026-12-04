"""podtok-admin: grant or revoke access to the review tool (/admin/review)."""

import argparse
import uuid

from sqlalchemy import func, select

from podtok_core.db import User, session_scope


def _find(session, who: str) -> list[User]:
    """Users matching a user id, or an email (case-insensitive)."""
    try:
        user = session.get(User, uuid.UUID(who))
        return [user] if user else []
    except ValueError:
        pass
    return list(session.scalars(select(User).where(func.lower(User.email) == who.strip().lower())))


def _set_admin(who: str, value: bool) -> int:
    with session_scope() as session:
        users = _find(session, who)
        if not users:
            print(f"no user matches {who}; sign up first")
            return 1
        if len(users) > 1:
            # Email sign-up doesn't verify addresses, so never grant to every account that
            # claims an email: make the operator pick one.
            print(f"{len(users)} accounts use {who}; pass the user id instead:")
            for user in users:
                print(f"  {user.id}  {user.auth_provider}  created {user.created_at:%Y-%m-%d}")
            return 1
        user = users[0]
        user.is_admin = value
        print(f"{user.id}  {user.email} ({user.auth_provider})  admin={'yes' if value else 'no'}")
    return 0


def _list() -> int:
    with session_scope() as session:
        for user in session.scalars(select(User).where(User.is_admin).order_by(User.email)):
            print(f"{user.id}  {user.email} ({user.auth_provider})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="podtok-admin", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    grant = commands.add_parser("grant", help="make a user an admin")
    grant.add_argument("who", help="email or user id")
    revoke = commands.add_parser("revoke", help="remove admin access")
    revoke.add_argument("who", help="email or user id")
    commands.add_parser("list", help="list admins")
    args = parser.parse_args(argv)
    if args.command == "list":
        return _list()
    return _set_admin(args.who, args.command == "grant")


if __name__ == "__main__":
    raise SystemExit(main())
