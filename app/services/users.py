"""User upsert shared by Feishu OAuth and dev login."""

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent import User


async def upsert_user(
    db: AsyncSession,
    *,
    feishu_open_id: str,
    name: str,
    email: str | None = None,
    avatar_url: str | None = None,
    union_id: str | None = None,
    default_role: str = "member",
) -> User:
    stmt = (
        pg_insert(User)
        .values(
            feishu_open_id=feishu_open_id,
            name=name,
            email=email,
            avatar_url=avatar_url,
            feishu_union_id=union_id,
            role=default_role,
            last_login_at=None,
        )
        .on_conflict_do_update(
            index_elements=[User.feishu_open_id],
            set_={
                "name": name,
                "email": email,
                "avatar_url": avatar_url,
                "feishu_union_id": union_id,
            },
        )
        .returning(User)
    )
    return (await db.execute(stmt)).scalar_one()
