"""One reservation per payment in flight. Unknown outcomes hold the balance."""

from uuid import uuid4
from db_provider import engine, one, run
from ledger import financial_status, replay, remember, locked, incident
import admin_control
from events import emit
from models import require, digest
from providers import Return, Review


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


async def reserve(actor, key, id, data, registry, step_up=False):
    actor.admin()
    async with engine.begin() as c:
        old, args = await replay(c, actor.id, "refund", key, dict(payment=id, **data))
        if old:
            return await one(c, "select * from refunds where id=:id", id=old)
        o, p = await payment(c, id)
        if step_up:
            await admin_control.consume(
                c,
                actor,
                "refunds:create",
                "refund.create",
                str(id),
                key,
                admin_control.refund_params(
                    id, data["amount_minor"], p["currency"], data["reason"]
                ),
            )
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
        return await settle(c, r, fact, hook)


async def settle(c, r, fact, hook=None, operator=None, source="bank_api", proof=None):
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
            and fact.local in (None, str(r["id"]))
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
    if state in ("SUCCEEDED", "FAILED"):
        await run(
            c,
            """insert into refund_proofs(refund_id,provider,account,operation,source,evidence,operator_id)
        values(:id,:provider,:account,:op,:source,:proof,:operator)""",
            id=r["id"],
            provider=p["provider"],
            account=p["provider_account_id"],
            op=fact.external,
            source=source,
            proof=proof or digest(vars(fact)),
            operator=operator,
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
    require(bank.account == p["provider_account_id"])
    try:
        fact = (
            await bank.get_refund(r["external_ref"])
            if r["external_ref"]
            else await bank.recover_refund(p, r)
        )
    except Review as exc:
        async with engine.begin() as c:
            await incident(c, "refund_statement_required", r["id"])
            if p["provider"] == "tbank":
                await run(
                    c,
                    "update refunds set next_check=null where id=:id and status in ('PENDING','UNKNOWN')",
                    id=r["id"],
                )
                if exc.args and exc.args[0] in ("REFUNDED", "PARTIAL_REFUNDED"):
                    await incident(c, "bank_reports_refund", r["id"])
        return
    await finalize(r, fact)


async def external(c, p, amount, actor):
    b = await balance(c, p)
    require(not b["reserved"] and 0 < amount <= p["amount_minor"] - b["total"])
    return await one(
        c,
        """insert into refunds(id,payment_id,actor,amount_minor,reason,status)
    values(:id,:pid,:actor,:amount,'bank_external','PENDING') returning *""",
        id=uuid4(),
        pid=p["id"],
        actor=actor,
        amount=amount,
    )


async def notification(row, bank):
    fact = await bank.get_refund(row["external_id"])
    require(fact.external == row["external_id"] and fact.state == "SUCCEEDED")
    async with engine.begin() as c:
        pointer = await one(
            c,
            "select id from payments where provider=:provider and provider_account_id=:account and provider_payment_id=:pid",
            **row,
            pid=fact.payment,
        )
        require(pointer, 404)
        _, p = await payment(c, pointer["id"])
        r = await one(
            c,
            "select * from refunds where payment_id=:pid and external_ref=:ext",
            pid=p["id"],
            ext=fact.external,
        )
        if not r and fact.local:
            r = await one(
                c,
                "select * from refunds where payment_id=:pid and id::text=:ref",
                pid=p["id"],
                ref=fact.local,
            )
            require(r)
        if not r:
            if (await balance(c, p))["reserved"]:
                await incident(c, "ambiguous_external_refund", row["id"])
                await run(
                    c, "update payments set refund_review=true where id=:id", id=p["id"]
                )
                await run(
                    c,
                    "update webhook_inbox set last_error='review',next_check=now()+interval '10 minutes' where id=:id",
                    id=row["id"],
                )
                return
            r = await external(c, p, fact.amount, 0)
        require(
            r["status"] != "FAILED"
            and r["amount_minor"] == fact.amount
            and r["external_ref"] in (None, fact.external)
        )
        await settle(c, r, fact, row, source="bank_webhook_read")


async def attest(actor, key, pid, data, step_up=False):
    actor.admin()
    async with engine.begin() as c:
        old, args = await replay(
            c, actor.id, "statement", key, dict(payment=pid, **data)
        )
        if old:
            return await one(c, "select * from refunds where id=:id", id=old)
        o, p = await payment(c, pid)
        if step_up:
            await admin_control.consume(
                c,
                actor,
                "refunds:reconcile",
                "refund.reconcile",
                str(pid),
                key,
                admin_control.refund_params(
                    pid, data["amount_minor"], p["currency"], data["reason"]
                ),
            )
        require(
            data["payment_ref"] == p["provider_payment_id"]
            and data["confirmed"] is True
        )
        if data["refund_id"]:
            r = await one(
                c,
                "select * from refunds where payment_id=:pid and id=:id",
                pid=pid,
                id=data["refund_id"],
            )
            require(
                r and r["status"] in ("UNKNOWN", "PENDING") and r["actor"] != actor.id
            )
        else:
            require(data["outcome"] == "SUCCEEDED")
            r = await external(c, p, data["amount_minor"], actor.id)
        fact = Return(
            data["operation"],
            data["payment_ref"],
            data["amount_minor"],
            data["outcome"],
        )
        result = await settle(
            c,
            r,
            fact,
            operator=actor.id,
            source="statement",
            proof=data["evidence_sha256"],
        )
        await remember(c, args, r["id"])
        return result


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


async def bank_alert(row, bank):
    """A signed payment-level alert never identifies an individual T-Bank refund."""
    d = await bank.call("GetState", PaymentId=row["external_id"])
    require(
        str(d["PaymentId"]) == row["external_id"]
        and d["OrderId"] == row["expected_ref"]
        and d["Status"] in ("PARTIAL_REFUNDED", "REFUNDED")
    )
    async with engine.begin() as c:
        ref = await one(
            c,
            "select id from payments where provider='tbank' and provider_account_id=:account and provider_payment_id=:external_id and merchant_order_ref=:expected_ref",
            **row,
        )
        require(ref, 404)
        _, p = await payment(c, ref["id"])
        if (await balance(c, p))["total"] < p["amount_minor"]:
            await incident(c, "statement_check", row["id"])
            await run(
                c, "update payments set refund_review=true where id=:id", id=p["id"]
            )
        await run(
            c,
            "update webhook_inbox set status='DONE',processed_at=now(),next_check=null where id=:id",
            id=row["id"],
        )
