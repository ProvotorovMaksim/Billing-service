import os, json, asyncio
from uuid import uuid4
import pytest
import events
from db_provider import engine, run
from tests.test_reliability import query, pay, Bank


async def records():
    b = Bank()
    await pay(b, "a")
    await pay(b, "b")
    async with engine.connect() as c:
        return (
            (await run(c, "select payload from outbox_events order by seq"))
            .scalars()
            .all()
        )


async def apply(c, e):
    await run(
        c, "update products set name=name||:x", x=str(e.get("aggregate_version", "F"))
    )


async def ack():
    pass


async def test_cursor(database):
    f, a, g, b = await records()
    assert [a["aggregate_version"], b["aggregate_version"]] == [1, 2]
    for e in [b, a] + [f] * 100 + [g]:
        await events.consume("x", json.dumps(e), apply, ack)
    assert await query("select name from products") == dict(name="Legacy2FF")
    assert await query("select count(*) n from consumer_inbox") == dict(n=4)
    assert await query("select version,repair from subscription_cursor") == dict(
        version=2, repair=True
    )

    async def fetch(sid):
        return dict(id=sid, aggregate_version=2)

    async def replace(c, snap):
        await run(c, "update products set name='repaired'")

    await events.repair_cursor("x", 1, fetch, replace)
    assert await query("select repair from subscription_cursor") == dict(repair=False)
    assert await query("select name from products") == dict(name="repaired")


async def test_reorder_kafka(database, monkeypatch):
    from confluent_kafka import Consumer

    addr = os.getenv("LOCAL_KAFKA")
    if not addr:
        pytest.skip("requires LOCAL_KAFKA")
    assert addr in ("127.0.0.1:39192", "kafka:9092")
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", addr)
    f, a, g, b = await records()
    topic = "reorder" + uuid4().hex
    prod = events.producer()
    for e in [a, b, a, f, f]:
        assert await asyncio.to_thread(
            events.send, prod, dict(topic=topic, aggregate_id="1", payload=e)
        )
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
        for i in range(5):
            m = await asyncio.to_thread(con.poll, 40)
            assert m and not m.error()

            async def commit():
                await asyncio.to_thread(con.commit, message=m, asynchronous=False)

            await events.consume(topic, m.value(), apply, commit)
        assert await query("select name from products") == dict(name="Legacy12F")
    finally:
        con.close()
