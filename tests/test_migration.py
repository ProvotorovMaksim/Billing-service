import os, asyncpg, asyncio
from uuid import uuid4
from sqlalchemy.engine import make_url


async def test_upgrade(database):
    url = make_url(os.environ["DATABASE_URL"])
    name = "fixture_" + uuid4().hex

    def dsn(url):
        return url.set(drivername="postgresql").render_as_string(hide_password=False)

    admin = await asyncpg.connect(dsn(url))

    async def upgrade(rev="head"):
        p = await asyncio.create_subprocess_exec(
            "alembic",
            "upgrade",
            rev,
            env=dict(
                os.environ,
                DATABASE_URL=url.set(database=name).render_as_string(
                    hide_password=False
                ),
            ),
            stderr=asyncio.subprocess.DEVNULL,
        )
        return await p.wait()

    await admin.execute("create database " + name)
    try:
        assert await upgrade("a2e06ff2436b") == 0
        db = await asyncpg.connect(dsn(url.set(database=name)))
        try:
            await db.execute("""insert into tariffs values(1,'old',12.345,30,'plan',now());
        insert into subscriptions values(1,2,1,'ACTIVE',now(),now()+interval '30 days');
        insert into payments values(1,1,2,12.34,'SUCCEEDED','old-id',now(),now())""")
            assert await upgrade("bill_expand") == 0
            assert await upgrade() != 0
            await db.execute("update tariffs set price=12.34")
            for _ in range(2):
                assert await upgrade() == 0
            assert (
                await db.fetchval(
                    "select count(*) from payments where amount_minor=1234 and state='LEGACY' and provider_payment_id='old-id' and order_id is null"
                )
                == 1
            )
            assert await db.fetchval("select count(*) from incidents") == 1
            assert not await db.fetchval("select verified from subscriptions")
            assert not await db.fetchval("select count(*) from outbox_events")
            for sql in [
                "select table_name,column_name,data_type,is_nullable,column_default from information_schema.columns where table_schema='public' order by 1,2",
                "select indexname,indexdef from pg_indexes where schemaname='public' order by 1",
                "select conname,pg_get_constraintdef(oid) from pg_constraint where connamespace='public'::regnamespace order by 1,2",
            ]:
                assert await db.fetch(sql) == await admin.fetch(sql)
        finally:
            await db.close()
    finally:
        await admin.execute("drop database " + name)
        await admin.close()
