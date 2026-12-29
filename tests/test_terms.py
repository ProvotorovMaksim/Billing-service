import asyncio
from datetime import timedelta
from models import Actor
from providers import Return
import refunds, jobs
from tests.test_reliability import query, pay, Bank, order, start
from db_provider import engine
import ledger


class Refunder(Bank):
    async def refund(self, p, r):
        return Return(
            str(r["id"]), p["provider_payment_id"], r["amount_minor"], "SUCCEEDED"
        )


async def give(b, p, key="refund", amount=12345):
    return await refunds.reserve(
        Actor(1, "admin"),
        key,
        p["id"],
        dict(reason="user", amount_minor=amount),
        lambda _: b,
    )


async def test_previous(database):
    b = Refunder()
    p = await pay(b, "first")
    await pay(b, "second")
    await give(b, p)
    await give(b, p)
    row = await query(
        "select effective_end-effective_start d,effective_start<=now() started from applied_entitlements where revoked_at is null"
    )
    assert row == dict(d=timedelta(days=30), started=True)
    assert await query(
        "select count(*) n from outbox_events where event_type='billing.subscription.adjusted'"
    ) == dict(n=1)
    assert await query("select aggregate_version from subscriptions") == dict(
        aggregate_version=3
    )


async def test_partial(database):
    b = Refunder()
    p = await pay(b, "a")
    before = await query("select end_date from subscriptions")
    await give(b, p, "r1", 2000)
    await give(b, p, "r2", 3000)
    assert await query("select end_date from subscriptions") == before
    await give(b, p, "r3", 7345)
    assert await query("select status from subscriptions") == dict(status="CANCELLED")
    assert await query(
        "select count(*) n from outbox_events where event_type='billing.subscription.revoked'"
    ) == dict(n=1)


async def test_race(database):
    b = Refunder()
    p = await pay(b, "a")
    await asyncio.gather(pay(b, "b"), give(b, p), jobs.expire())
    assert await query(
        "select status,end_date>now()+interval '29 days' valid from subscriptions"
    ) == dict(status="ACTIVE", valid=True)
    assert await query(
        "select count(*) n from applied_entitlements where revoked_at is null"
    ) == dict(n=1)


async def test_review(database):
    b = Refunder()
    p = await pay(b, "a")
    await query(
        "update applied_entitlements set effective_start=null returning payment_id"
    )
    assert (await give(b, p))["status"] == "SUCCEEDED"
    assert await query("select verified from subscriptions") == dict(verified=False)
    assert await query("select kind from incidents") == dict(kind="entitlement_review")


async def test_expired(database):
    b = Refunder()
    p = await pay(b, "a")
    await query("update subscriptions set end_date=now()-interval '1 day' returning id")
    assert await jobs.expire()
    await give(b, p)
    assert await query("select status from subscriptions") == dict(status="EXPIRED")


async def test_conflict(database):
    b = Refunder()
    p = await start(b, await order())
    await query("update subscriptions set status='ACTIVE',verified=false returning id")
    async with engine.begin() as c:
        await ledger.apply(c, p, b.fact)
    assert await query("select count(*) n from applied_entitlements") == dict(n=0)
    await give(b, p)
    assert await query("select status from orders") == dict(status="REFUNDED")
    assert await query("select count(*) n from outbox_events") == dict(n=2)


async def test_double_return(database):
    a, b = Refunder(), Refunder()
    o = await order()
    p = await start(a, o)
    a.fact.state = "CANCELLED"
    async with engine.begin() as c:
        await ledger.apply(c, p, a.fact)
    q = await start(b, o, "new")
    a.fact.state = "SUCCEEDED"
    for attempt, bank in [(q, b), (p, a)]:
        async with engine.begin() as c:
            await ledger.apply(c, attempt, bank.fact)
    await give(a, p)
    assert await query("select status from orders") == dict(status="PAID")
    assert await query("select status from subscriptions") == dict(status="ACTIVE")
    await give(b, q, "second")
    assert await query("select status from orders") == dict(status="REFUNDED")
    assert await query("select status from subscriptions") == dict(status="CANCELLED")
