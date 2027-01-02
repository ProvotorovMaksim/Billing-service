"""Outbox store and ordered polling. Lease tokens are unique per claim."""

import asyncio, json, os
from uuid import uuid4, UUID
from datetime import datetime, UTC
from db_provider import engine, one, run
from models import digest
from settings import brokers


async def emit(c, kind, order, payment, **extra):
    sid = order["subscription_id"]
    data = {
        k: order[k]
        for k in (
            "product_id",
            "user_id",
            "subscription_id",
            "amount_minor",
            "currency",
        )
    }
    data.update(
        order_id=str(order["id"]),
        payment_id=payment["id"],
        provider=payment["provider"],
        **extra,
    )
    eid = uuid4()
    envelope = dict(
        event_id=str(eid),
        event_type="billing." + kind,
        schema_version=1,
        occurred_at=datetime.now(UTC).isoformat(),
        aggregate_id=str(sid),
        correlation_id=str(order["id"]),
        data=data,
    )

    if kind.startswith("subscription."):
        version = await one(
            c,
            "update subscriptions set aggregate_version=aggregate_version+1 where id=:id returning aggregate_version",
            id=sid,
        )
        envelope.update(version)

    async def append(event_id, topic, payload):
        await run(
            c,
            """insert into outbox_events(event_id,event_type,aggregate_type,aggregate_id,topic,payload)
    values(:id,:kind,'subscription',:sid,:topic,cast(:body as jsonb))""",
            id=event_id,
            kind=envelope["event_type"],
            sid=str(sid),
            topic=topic,
            body=json.dumps(payload),
        )

    await append(eid, "billing.events.v1", envelope)
    topic = os.getenv("LEGACY_TOPIC")
    if topic and kind == "payment.succeeded" and not extra.get("duplicate_order"):
        legacy_id = uuid4()
        await append(
            legacy_id,
            topic,
            dict(
                event_id=str(legacy_id),
                user_id=data["user_id"],
                subscription_id=sid,
                payment_id=payment["provider_payment_id"],
            ),
        )


async def claim():
    async with engine.begin() as c:
        return await one(
            c,
            """WITH pick AS (
    SELECT e.event_id FROM outbox_events e WHERE published_at is null and next_retry_at<=now()
    and (lease_until is null or lease_until<now())
    and not exists(select 1 from outbox_events x where x.aggregate_id=e.aggregate_id and x.seq<e.seq and x.published_at is null)
    ORDER BY seq LIMIT 1 FOR UPDATE SKIP LOCKED)
    UPDATE outbox_events o SET lease_owner=:lease,lease_until=now()+interval '60 seconds',attempts=attempts+1
    FROM pick WHERE o.event_id=pick.event_id RETURNING o.*""",
            lease=uuid4(),
        )


async def finish(row, success):
    async with engine.begin() as c:
        return (
            await run(
                c,
                """update outbox_events set lease_owner=null, lease_until=null,
    published_at=case when :ok then now() else null end,
    last_error=case when :ok then null else 'delivery' end,
    next_retry_at=now()+make_interval(secs=>least(600,2^least(attempts,10))+random())
    where event_id=:id and lease_owner=:lease and lease_until>now() and published_at is null""",
                ok=success,
                id=row["event_id"],
                lease=row["lease_owner"],
            )
        ).rowcount == 1


def producer():
    from confluent_kafka import Producer

    config = {
        "bootstrap.servers": brokers(),
        "acks": "all",
        "enable.idempotence": True,
        "delivery.timeout.ms": 10000,
    }
    if not brokers():
        raise RuntimeError("Missing brokers")
    if os.getenv("APP_ENV") == "production":
        config.update(
            {
                "security.protocol": "SSL",
                "ssl.ca.location": os.environ["KAFKA_CA"],
                "ssl.certificate.location": os.environ["KAFKA_CERT"],
                "ssl.key.location": os.environ["KAFKA_KEY"],
            }
        )
    return Producer(config)


def send(producer, row):
    ack = []
    producer.produce(
        row["topic"],
        key=row["aggregate_id"],
        value=json.dumps(row["payload"]).encode(),
        on_delivery=lambda err, msg: ack.append(err is None and msg is not None),
    )
    return producer.flush(12) == 0 and ack == [True]


async def publish(producer):
    row = await claim()
    if not row:
        return False
    try:
        ok = await asyncio.to_thread(send, producer, row)
    except Exception:
        ok = False
    confirmed = await finish(row, ok)
    print(
        json.dumps(
            dict(
                event_id=str(row["event_id"]),
                aggregate_id=row["aggregate_id"],
                published=confirmed and ok,
            )
        ),
        flush=True,
    )
    return True


async def consume(name, raw, effect, commit):
    """Reference subscriber: no Kafka offsets committed before DB success."""
    try:
        event = json.loads(raw)
        eid = UUID(event["event_id"])
        data = event["data"]
        UUID(data["order_id"])
        if (
            type(event["schema_version"]) is not int
            or event["correlation_id"] != data["order_id"]
            or event["aggregate_id"] != str(data["subscription_id"])
            or data["currency"] != "RUB"
            or data["provider"] not in (("tbank", "yookassa", "synthetic") if __import__("os").getenv("APP_ENV") == "test" else ("tbank", "yookassa"))
            or not datetime.fromisoformat(event["occurred_at"]).tzinfo
        ):
            raise ValueError()
        if event["event_type"].startswith("billing.subscription."):
            v = event.get("aggregate_version")
            if "aggregate_version" in event and (
                type(v) is not int or v < 1 or v > 9223372036854775807
            ):
                raise ValueError()
            if not datetime.fromisoformat(data["ends_at"]).tzinfo or data["status"] != (
                {
                    "billing.subscription.expired": "EXPIRED",
                    "billing.subscription.revoked": "CANCELLED",
                }.get(event["event_type"], "ACTIVE")
            ):
                raise ValueError()
        if event["event_type"] == "billing.refund.succeeded":
            UUID(data["refund_id"])
        if (
            event["schema_version"] != 1
            or not isinstance(event["data"], dict)
            or event["event_type"]
            not in {
                "billing." + s
                for s in (
                    "payment.succeeded",
                    "payment.failed",
                    "subscription.activated",
                    "subscription.expired",
                    "subscription.adjusted",
                    "subscription.revoked",
                    "subscription.renewed",
                    "refund.succeeded",
                )
            }
        ):
            raise ValueError()
        for field in (
            "user_id",
            "product_id",
            "subscription_id",
            "payment_id",
            "amount_minor",
        ):
            if type(event["data"][field]) is not int or event["data"][field] <= 0:
                raise ValueError()
    except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
        async with engine.begin() as c:
            await run(
                c,
                "insert into quarantine(consumer_name,digest) values(:n,:d) on conflict do nothing",
                n=name,
                d=digest(raw),
            )
    else:
        async with engine.begin() as c:
            if await one(
                c,
                "insert into consumer_inbox(consumer_name,event_id) values(:n,:id) on conflict do nothing returning event_id",
                n=name,
                id=eid,
            ):
                if not event["event_type"].startswith(
                    "billing.subscription."
                ) or await advance(
                    c, name, data["subscription_id"], event.get("aggregate_version")
                ):
                    await effect(c, event)
    await commit()


async def advance(c, name, sid, version, repair=False):
    args = dict(name=name, sid=sid)
    await run(
        c,
        "insert into subscription_cursor(consumer_name,sid) values(:name,:sid) on conflict do nothing",
        **args,
    )
    row = await one(
        c,
        "select * from subscription_cursor where consumer_name=:name and sid=:sid for update",
        **args,
    )
    if version is None:
        await run(
            c,
            "update subscription_cursor set repair=true where consumer_name=:name and sid=:sid",
            **args,
        )
        return False
    if version < row["version"] or (
        version == row["version"] and not (repair and row["repair"])
    ):
        return False
    gap = not repair and (row["repair"] or version > row["version"] + 1)
    await run(
        c,
        "update subscription_cursor set version=:v,repair=:gap where consumer_name=:name and sid=:sid",
        **args,
        v=version,
        gap=gap,
    )
    return True


async def repair_cursor(name, sid, fetch, replace):
    """fetch reads the trusted snapshot outside the transaction. replace is a local upsert."""
    snap = await fetch(sid)
    if snap["id"] != sid or type(snap["aggregate_version"]) is not int:
        raise ValueError()
    async with engine.begin() as c:
        if await advance(c, name, sid, snap["aggregate_version"], True):
            await replace(c, snap)
