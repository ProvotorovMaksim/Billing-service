import asyncio, httpx, pytest
from pydantic import SecretStr
from fastapi import HTTPException
from providers import TBank, Yoo, Return, token
from models import Actor
from tests.test_reliability import Bank, order, start, pay, query, counts
import ledger, refunds
from db_provider import engine


def test_signature():
    d = dict(
        TerminalKey="1234567890DEMO",
        OrderId="000000",
        Success=True,
        Status="AUTHORIZED",
        PaymentId="0000000",
        ErrorCode="0",
        Amount="1111",
        CardId="000000",
        Pan="200000******0000",
        ExpDate="1111",
        RebillId="000000",
    )
    assert (
        token(d, "1" * 11)
        == "1c0964277d0213349243065a0d5b838b8e90d2d25f740d0f2767836e710e80c8"
    )
    d.update(Amount=1111, DATA={})
    t = TBank(None, d["TerminalKey"], SecretStr("1" * 11))
    d["Token"] = token(d, "1" * 11)
    assert t.verify(d)["external"] == "0000000"
    d["Amount"] = 1
    with pytest.raises(HTTPException):
        t.verify(d)


def test_yoo():
    y = Yoo(None, "shop", SecretStr("mock"))
    assert (
        y.verify(
            dict(type="notification", event="payment.succeeded", object={"id": "aa-bb"})
        )["external"]
        == "aa-bb"
    )
    with pytest.raises(HTTPException):
        y.verify(
            dict(type="notification", event="payment.succeded", object={"id": "bad"})
        )


async def test_bank_reads(database, monkeypatch):
    monkeypatch.setenv("TBANK_BEARER", "mock")
    b = Bank()
    p = await start(b, await order())
    state = dict(
        TerminalKey="test",
        Success=True,
        ErrorCode="0",
        Status="AUTHORIZED",
        OrderId=p["merchant_order_ref"],
        PaymentId=1,
        Amount=12345,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=state))
    ) as client:
        bank = TBank(client, "test", SecretStr("mock"))
        for raw, n in [("AUTHORIZED", 0), ("CONFIRMED", 1)]:
            state["Status"] = raw
            fact = await bank.get_payment("1")
            async with engine.begin() as c:
                await ledger.apply(c, p, fact)
            assert (await counts())["a"] == n


async def test_wrong(database):
    b = Bank()
    p = await start(b, await order())
    for field, bad in [
        ("ref", "alien"),
        ("amount", 12),
        ("account", "wrong"),
        ("currency", "USD"),
        ("external", "wrong"),
    ]:
        orig = getattr(b.fact, field)
        setattr(b.fact, field, bad)
        with pytest.raises(HTTPException):
            async with engine.begin() as c:
                await ledger.apply(c, p, b.fact)
        setattr(b.fact, field, orig)
    assert await counts() == dict(o=1, p=1, a=0, e=0)


async def test_switch(database):
    a, b = Bank(), Bank()
    o = await order()
    p = await start(a, o)
    a.fact.state = "FAILED"
    async with engine.begin() as c:
        await ledger.apply(c, p, a.fact)
    await query("update products set provider='tbank' returning id")
    q = await start(b, o, "new")
    assert q["provider"] == "tbank"
    a.fact.state = "SUCCEEDED"
    for attempt, bank in [(q, b), (p, a)]:
        async with engine.begin() as c:
            await ledger.apply(c, attempt, bank.fact)
    assert await counts() == dict(o=1, p=2, a=1, e=4)
    assert await query(
        "select count(distinct payload->'data'->>'payment_id') n from outbox_events where event_type='billing.payment.succeeded'"
    ) == dict(n=2)
    assert await query("select kind from incidents") == dict(kind="double_payment")
    assert await query(
        "select count(*) n from payments where state='SUCCEEDED'"
    ) == dict(n=2)


async def test_refund(database):
    b = Bank()
    p = await pay(b, "a")
    calls = []

    async def refund(p, r):
        calls.append(1)
        return Return(
            str(r["id"]), p["provider_payment_id"], r["amount_minor"], "SUCCEEDED"
        )

    b.refund = refund

    async def reserve(key, n):
        return await refunds.reserve(
            Actor(1, "admin"),
            key,
            p["id"],
            dict(reason="user", amount_minor=n),
            lambda _: b,
        )

    rows = await asyncio.gather(
        *(reserve(str(i), 8000) for i in range(5)), return_exceptions=True
    )
    assert sum(isinstance(x, HTTPException) for x in rows) == 4 and len(calls) == 1
    assert await query("select status from orders") == dict(status="PARTIAL")
    await reserve("final", 4345)
    await reserve("final", 4345)
    assert len(calls) == 2 and await query("select status from orders") == dict(
        status="REFUNDED"
    )
    assert await query("select end_date<=now() as ended from subscriptions") == dict(
        ended=True
    )


async def test_unknown_refund(database):
    b = Bank()
    p = await pay(b, "a")

    async def timeout(p, r):
        raise TimeoutError()

    b.refund = timeout

    async def reserve(key):
        return await refunds.reserve(
            Actor(1, "admin"),
            key,
            p["id"],
            dict(reason="user", amount_minor=12345),
            lambda _: b,
        )

    assert (await reserve("first"))["status"] == "UNKNOWN"
    with pytest.raises(HTTPException):
        await reserve("second")
    assert await query("select count(*) n from refunds") == dict(n=1)
    assert await query("select status from orders") == dict(status="PAID")
