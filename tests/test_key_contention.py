"""Force overlap before commit, independently of host speed."""

import asyncio

import pytest
from fastapi import HTTPException

import ledger
from db_provider import engine, one, run

pytestmark = pytest.mark.usefixtures("database")


@pytest.mark.parametrize("rollback", [False, True])
async def test_uncommitted_order(monkeypatch, rollback):
    observed = asyncio.Event()
    release = asyncio.Event()

    async def probe(c, sql, **args):
        row = await one(c, sql, **args)
        if row and row.get("acquired") is False and row["resource"] is None:
            observed.set()
            await release.wait()
        return row

    monkeypatch.setattr(ledger, "one", probe)

    async def buy(c):
        return await ledger.order_in(c, 2, "same", {"tariff_id": 1})

    async def contender():
        async with engine.begin() as c:
            await run(c, "set local lock_timeout='100ms'")
            return await buy(c)

    async with engine.begin() as c:
        first = await buy(c)
        task = asyncio.create_task(contender())
        try:
            await asyncio.wait_for(observed.wait(), 10)
            assert not task.done()
            if rollback:
                await c.rollback()
            else:
                await c.commit()
        finally:
            release.set()
            result = await task

    assert (result["id"] != first["id"]) == rollback
    async with engine.begin() as c:
        await run(c, "set transaction read only")
        assert (await buy(c))["id"] == result["id"]
        assert await one(c, "select resource from api_keys") == {
            "resource": str(result["id"])
        }
        assert await one(c, "select id from orders") == {"id": result["id"]}
        with pytest.raises(HTTPException) as exc:
            await ledger.order_in(c, 2, "same", {"tariff_id": 9})
        assert exc.value.status_code == 409
