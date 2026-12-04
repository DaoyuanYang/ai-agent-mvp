"""Set a user's role. Bootstrap tool for the first admin.

    uv run python -m scripts.set_user_role --open-id ou_xxx --role admin
    uv run python -m scripts.set_user_role --name 张三 --role manager
"""

import argparse
import asyncio

from sqlalchemy import select

from app.db.models.agent import User
from app.db.session import dispose_engine, get_session_factory

ROLES = ("admin", "manager", "member")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--open-id")
    who.add_argument("--name")
    parser.add_argument("--role", required=True, choices=ROLES)
    args = parser.parse_args()

    factory = get_session_factory()
    async with factory() as db:
        stmt = select(User)
        stmt = (
            stmt.where(User.feishu_open_id == args.open_id)
            if args.open_id
            else stmt.where(User.name == args.name)
        )
        users = (await db.execute(stmt)).scalars().all()
        if not users:
            print("user not found")
            return 1
        for user in users:
            user.role = args.role
            user.scope_version += 1
        await db.commit()
        for user in users:
            print(f"{user.name} ({user.feishu_open_id}) -> {user.role}")
    await dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
