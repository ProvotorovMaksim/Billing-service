"""One reservation per payment in flight. Unknown outcomes hold the balance."""

from uuid import uuid4
from db_provider import engine, one, run
from ledger import financial_status, replay, remember, locked, incident
from events import emit
from models import require


async def payment(c, id):
    p = await one(c, "select * from payments where id=:id", id=id)
    require(p and p["state"] == "SUCCEEDED", 409)
    return await locked(c, p)


async def balance(c, p):
    return await one(
        c,
        """select coalesce(sum(amount_minor) filter(where status='SUCCEEDED'),0) as total,
 count(*) filter(where status in ('PENDING','UNKNOWN')) as reserved from refunds where payment_id=:id""",
        id=p["id"],
    )


async def reserve(actor, key, id, data, registry):
    actor.admin()
    async with engine.begin() as c:
        old, args = await replay(c, actor.id, "refund", key, dict(payment=id, **data))
        if old:
            return await one(c, "select * from refunds where id=:id", id=old)
        o, p = await payment(c, id)
        require(not p["refund_review"])
        bank = registry(p["provider"])
        require(bank.account == p["provider_account_id"])
        b = await balance(c, p)
        p["returned"] = b["total"]
        require(
            not b["reserved"]
            and 0 < data["amount_minor"] <= p["amount_minor"] - b["total"]
        )
        r = await one(
            c,
            """insert into refunds(id,payment_id,actor,amount_minor,reason,status,next_check)
    values(:id,:p,:actor,:amount_minor,:reason,'PENDING',now()+interval '2 minutes') returning *""",
            id=uuid4(),
            p=id,
            actor=actor.id,
            **data,
        )
        await remember(c, args, r["id"])
    try:
        fact = await bank.refund(p, r)
    except Exception:
        fact = None
    return await finalize(r, fact)


async def finalize(r, fact, hook=None):
    async with engine.begin() as c:
        if hook:
            await run(
                c,
                "update webhook_inbox set status='DONE',processed_at=now(),next_check=null where id=:i",
                i=hook["id"],
            )
        o, p = await payment(c, r["payment_id"])
        r = await one(c, "select * from refunds where id=:id for update", id=r["id"])
        if r["status"] in ("SUCCEEDED", "FAILED"):
            return r
        if fact:
            require(
                fact.payment == p["provider_payment_id"]
                and fact.amount == r["amount_minor"]
                and fact.external
                and r["external_ref"] in (None, fact.external),
                422,
            )
        state = fact.state if fact else "UNKNOWN"
        result = await one(
            c,
            """update refunds set status=:state,external_ref=coalesce(:ref,external_ref),updated_at=now(),
    next_check=case when :done then null else now()+interval '5 minutes' end where id=:id returning *""",
            state=state,
            ref=fact.external if fact else None,
            done=state in ("SUCCEEDED", "FAILED"),
            id=r["id"],
        )
        if state == "UNKNOWN":
            await incident(c, "refund_unknown", r["id"])
        if state != "SUCCEEDED":
            return result
        total = (await balance(c, p))["total"]
        require(total <= p["amount_minor"])
        full = total == p["amount_minor"]
        applied = await one(
            c, "select * from applied_entitlements where payment_id=:i", i=p["id"]
        )
        await emit(
            c,
            "refund.succeeded",
            o,
            p,
            refund_id=str(r["id"]),
            amount_minor=r["amount_minor"],
            full=full,
        )
        await financial_status(c, o)
        if applied and full:
            await adjust(c, o, p)
        return result


async def reconcile(r, registry):
    async with engine.connect() as c:
        p = await one(c, "select * from payments where id=:i", i=r["payment_id"])
    bank = registry(p["provider"])
    require(bank.account == p["provider_account_id"] and r["external_ref"])
    await finalize(r, await bank.get_refund(r["external_ref"]))


async def notification(row, bank):
    fact = await bank.get_refund(row["external_id"])
    require(fact.external == row["external_id"])
    async with engine.connect() as c:
        r = await one(
            c,
            """select r.* from refunds r join payments p on p.id=r.payment_id where p.provider=:provider and p.provider_account_id=:account and p.provider_payment_id=:pid and r.external_ref=:external_id""",
            **row,
            pid=fact.payment,
        )
    require(r, 404)
    await finalize(r, fact, row)


async def adjust(c, o, p):
    """Lock first, then compute the unconsumed part of this grant only."""
    s = await one(
        c,
        "select * from subscriptions where id=:id for update",
        id=o["subscription_id"],
    )
    now = (await one(c, "select clock_timestamp() stamp"))["stamp"]
    periods = (
        (
            await run(
                c,
                """select * from applied_entitlements where subscription_id=:sid and revoked_at is null order by effective_start,payment_id for update""",
                sid=s["id"],
            )
        )
        .mappings()
        .all()
    )
    target = next((x for x in periods if x["payment_id"] == p["id"]), None)
    if (
        not target
        or any(
            not x["effective_start"]
            or not x["effective_end"]
            or x["effective_end"] <= x["effective_start"]
            for x in periods
        )
        or any(
            x["effective_end"] > y["effective_start"]
            for x, y in zip(periods, periods[1:])
        )
        or (s["status"] == "ACTIVE" and s["end_date"] != periods[-1]["effective_end"])
    ):
        await incident(c, "entitlement_review", p["id"])
        await run(
            c,
            "update subscriptions set verified=false,updated_at=now() where id=:id",
            id=s["id"],
        )
        await emit(
            c,
            "subscription.revoked",
            o,
            p,
            status="CANCELLED",
            ends_at=now.isoformat(),
            review=True,
        )
        return
    await run(
        c,
        "update applied_entitlements set revoked_at=:now where payment_id=:pid",
        now=now,
        pid=p["id"],
    )
    if target["effective_end"] <= now or s["status"] != "ACTIVE":
        return
    cut = target["effective_end"] - max(now, target["effective_start"])
    end = s["end_date"] - cut
    await run(
        c,
        """update applied_entitlements set effective_start=effective_start-CAST(:cut AS interval),effective_end=effective_end-CAST(:cut AS interval)
 where subscription_id=:sid and revoked_at is null and effective_start>=:boundary""",
        cut=cut,
        sid=s["id"],
        boundary=target["effective_end"],
    )
    status = "ACTIVE" if end > now else "CANCELLED"
    await run(
        c,
        "update subscriptions set end_date=:end,status=cast(:status as subscriptionstatus),updated_at=now() where id=:id",
        end=end,
        status=status,
        id=s["id"],
    )
    await emit(
        c,
        "subscription.adjusted" if status == "ACTIVE" else "subscription.revoked",
        o,
        p,
        status=status,
        ends_at=end.isoformat(),
    )
