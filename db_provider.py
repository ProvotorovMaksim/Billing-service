"""The caller owns engine.begin(). No intermediate commits."""

from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy import text
from settings import db_url

engine = create_async_engine(
    db_url(),
    pool_pre_ping=True,
    hide_parameters=True,
    connect_args={
        "command_timeout": 12,
        "server_settings": {"timezone": "UTC", "lock_timeout": "5000"},
    },
)


async def run(c, sql, **args):
    return await c.execute(text(sql), args)


async def one(c, sql, **args):
    row = (await run(c, sql, **args)).mappings().one_or_none()
    return dict(row) if row else None


async def lock(c, key):
    await run(c, "select pg_advisory_xact_lock(hashtextextended(:k,0))", k=key)
