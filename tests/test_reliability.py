import asyncio, json
from types import SimpleNamespace as NS
from datetime import timedelta
import pytest
from fastapi import HTTPException
import ledger, events, jobs
from db_provider import engine, one, run

pytestmark = pytest.mark.usefixtures("database")


async def query(sql):
    async with engine.begin() as c:
        return await one(c, sql)


async def order(key="key", uid=2):
    async with engine.begin() as c:
        return await ledger.order_in(c, uid, key, dict(tariff_id=1))


class Bank:
    account = "test"
    calls = 0

    async def create_payment(self, p):
        self.calls += 1
        self.fact = NS(
            account=self.account,
            ref=p["merchant_order_ref"],
            amount=12345,
            currency="RUB",
            external=str(p["id"]),
            state="SUCCEEDED",
            raw="paid",
        )
        if getattr(self, "timeout", False):
            raise TimeoutError
        return NS(external=self.fact.external, url="https://example.org")

    async def reconcile_order(self, p):
        return self.fact

    async def get_payment(self, e):
        return self.fact


async def start(b, o, key="key"):
    async with engine.begin() as c:
        p, bank = await ledger.attempt(c, 2, key, o["id"], lambda _: b)
    return await ledger.initiate(p, bank)


async def pay(b, key):
    p = await start(b, await order(key), key)
    async with engine.begin() as c:
        await ledger.apply(c, p, b.fact)
    return p


async def counts():
    return await query(
        "select (select count(*) from orders) o,(select count(*) from payments) p,(select count(*) from applied_entitlements) a,(select count(*) from outbox_events) e"
    )


async def test_concurrent():
    b = Bank()

    async def buy():
        return await start(b, await order())

    ps = await asyncio.gather(*(buy() for _ in range(24)))
    assert b.calls == 1 and len({p["id"] for p in ps}) == 1
    with pytest.raises(HTTPException) as e:
        async with engine.begin() as c:
            await ledger.order_in(c, 2, "key", dict(tariff_id=3))
    assert e.value.status_code == 409

    async def notify():
        await ledger.process(
            await ledger.accept(
                "yookassa", "test", dict(external=b.fact.external, kind="payment")
            ),
            b,
        )

    await asyncio.gather(*(notify() for _ in range(24)))
    assert await counts() == dict(o=1, p=1, a=1, e=2)
    assert await query("select duplicates,status from webhook_inbox") == dict(
        duplicates=23, status="DONE"
    )
    s = await query("select * from subscriptions")
    assert s["end_date"] - s["start_date"] == timedelta(days=30)


async def test_rollback(monkeypatch):
    b = Bank()
    p = await start(b, await order())

    async def fail(*a, **kw):
        if kw:
            raise RuntimeError()

    monkeypatch.setattr(ledger, "emit", fail)
    with pytest.raises(RuntimeError):
        async with engine.begin() as c:
            await ledger.apply(c, p, b.fact)
    assert await counts() == dict(o=1, p=1, a=0, e=0)
    assert await query(
        "select p.state,o.status,s.verified from payments p,orders o,subscriptions s"
    ) == dict(state="PENDING", status="PAYMENT_PENDING", verified=False)


async def test_lost():
    b = Bank()
    b.timeout = True
    o = await order()
    await query("update tariffs set amount_minor=345,period_days=3 returning id")
    p = await start(b, o)
    assert p["state"] == "UNKNOWN" and p["amount_minor"] == 12345
    with pytest.raises(HTTPException):
        await start(Bank(), o, "new")
    assert await jobs.check("payments", lambda _: b)
    assert (await counts())["a"] == 1 and b.calls == 1
    assert (await query("select end_date-start_date as d from subscriptions"))[
        "d"
    ] == timedelta(days=30)


async def test_renew():
    b = Bank()
    await pay(b, "a")
    await pay(b, "b")
    assert (await query("select end_date-start_date as d from subscriptions"))[
        "d"
    ] == timedelta(days=60)
    await query(
        "update subscriptions set start_date=now()-interval '61 days',end_date=now()-interval '1 day' returning id"
    )
    await asyncio.gather(jobs.expire(), pay(b, "c"))
    assert await query(
        "select status,end_date-start_date as d from subscriptions"
    ) == dict(status="ACTIVE", d=timedelta(days=30))


async def test_leases():
    await pay(Bank(), "a")
    rows = await asyncio.gather(*(events.claim() for _ in range(5)))
    (r,) = [x for x in rows if x]
    await query(
        "update outbox_events set lease_until=now()-interval '2 minutes' where lease_owner is not null returning seq"
    )
    new = await events.claim()
    assert new["event_id"] == r["event_id"] and not await events.finish(r, True)
    assert await events.finish(new, False)
    assert not await events.claim()
    await query(
        "update outbox_events set next_retry_at=now() where attempts>0 returning seq"
    )
    assert await events.finish(await events.claim(), True)
    assert (await events.claim())["seq"] > r["seq"]


async def test_consumer():
    await pay(Bank(), "a")
    data = json.dumps((await events.claim())["payload"])
    offsets = []

    async def commit():
        offsets.append(1)

    async def fail(c, e):
        raise TimeoutError()

    async def effect(c, e):
        await run(c, "update products set name=name||'x'")

    with pytest.raises(TimeoutError):
        await events.consume("test", data, fail, commit)
    assert not offsets
    for raw in (data, data, "!"):
        await events.consume("test", raw, effect, commit)
    assert len(offsets) == 3 and await query("select name from products") == {
        "name": "Legacyx"
    }
    assert await query("select count(*) n from quarantine") == {"n": 1}


async def test_early():
    b = Bank()
    async with engine.begin() as c:
        p, _ = await ledger.attempt(c, 2, "key", (await order())["id"], lambda _: b)
    result = await b.create_payment(p)

    async def response(p):
        return result

    b.create_payment = response
    await ledger.process(
        await ledger.accept(
            "yookassa", "test", dict(external=b.fact.external, kind="payment")
        ),
        b,
    )
    assert (await ledger.initiate(p, b))["state"] == "SUCCEEDED"
    b.fact.state = "CANCELLED"
    async with engine.begin() as c:
        await ledger.apply(c, p, b.fact)
    assert await query("select state from payments") == {"state": "SUCCEEDED"}


async def test_broker(monkeypatch):
    import os
    from confluent_kafka import Consumer, Producer
    from uuid import uuid4

    if not os.getenv("LOCAL_KAFKA"):
        pytest.skip("requires isolated LOCAL_KAFKA")
    addr = os.environ["LOCAL_KAFKA"]
    assert addr in ("127.0.0.1:39192", "kafka:9092")
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", addr)
    await pay(Bank(), "a")
    down = Producer(
        {"bootstrap.servers": "127.0.0.1:1", "delivery.timeout.ms": 500, "log_level": 0}
    )
    assert await events.publish(down)
    assert await query(
        "select last_error,published_at from outbox_events where attempts>0"
    ) == dict(last_error="delivery", published_at=None)
    topic = "test" + uuid4().hex
    async with engine.begin() as c:
        await run(
            c, "update outbox_events set next_retry_at=now(),topic=:topic", topic=topic
        )
    prod = events.producer()
    r = await events.claim()
    assert await asyncio.to_thread(events.send, prod, r)
    await query(
        "update outbox_events set lease_until=now()-interval '2 minutes' where lease_owner is not null returning seq"
    )
    assert await events.publish(prod)
    con = Consumer(
        {
            "bootstrap.servers": addr,
            "group.id": topic,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
    )
    try:
        con.subscribe([topic])

        async def effect(c, e):
            await run(c, "update products set name=name||'x'")

        for _ in range(2):
            m = await asyncio.to_thread(con.poll, 20)
            assert (
                m
                and not m.error()
                and json.loads(m.value())["event_id"] == str(r["event_id"])
            )

            async def commit():
                await asyncio.to_thread(con.commit, message=m, asynchronous=False)

            await events.consume(topic, m.value(), effect, commit)
        assert await query("select name from products") == dict(name="Legacyx")
    finally:
        con.close()
