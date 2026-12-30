"""All financial transitions take locks in order -> payment -> subscription order."""

import asyncio
from weakref import WeakValueDictionary
from uuid import uuid4
from datetime import timedelta
from db_provider import engine, run, one, lock
from models import digest, require, transition, minor
from events import emit


async def replay(c, uid, scope, key, data):
    args = dict(u=uid, s=scope, k=key, h=digest(data))
    if scope in ("order", "attempt"):
        # READ COMMITTED gives each probe a fresh snapshot. Only the elected
        # writer touches the unique index. A hash collision can delay a claim
        # but never selects a resource (the lookup uses the full key).
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5
        delay = 0.05
        while True:
            row = await one(
                c,
                """with saved as materialized (
                     select request_hash,resource from api_keys
                     where subject=:u and scope=:s and key=:k
                   )
                   select request_hash,resource,false as acquired from saved
                   union all
                   select null,null,pg_try_advisory_xact_lock(76192,hashtext(:gate))
                   where not exists (select from saved)""",
                gate=digest([uid, scope, key]),
                **args,
            )
            if row["resource"] is not None:
                require(row["resource"] and row["request_hash"] == args["h"])
                return row["resource"], args
            if row["acquired"]:
                break
            remaining = deadline - loop.time()
            require(remaining > 0, 503)
            await asyncio.sleep(min(delay, remaining))
            delay = min(delay * 2, 0.5)
    # A previous owner could commit between snapshot and election. Keep
    # the unique constraint and read the winner in a separate statement.
    winner = await one(
        c,
        """insert into api_keys(subject,scope,key,request_hash,resource)
        values(:u,:s,:k,:h,'') on conflict do nothing returning key""",
        **args,
    )
    if winner:
        return None, args
    old = await one(
        c, "select * from api_keys where subject=:u and scope=:s and key=:k", **args
    )
    require(old and old["resource"] and old["request_hash"] == args["h"])
    return old["resource"], args


async def remember(c, args, id):
    await run(
        c,
        "update api_keys set resource=:id where subject=:u and scope=:s and key=:k and request_hash=:h and resource=''",
        **args,
        id=str(id),
    )


_creating = {}


async def _single_writer(operation, c, uid, scope, key, *args):
    # Avoid a burst of polling on the same local miss. Never share uncommitted
    # results. On wakeup each caller still verifies the key in PostgreSQL.
    identity = (asyncio.get_running_loop(), uid, scope, key)
    pending = _creating.get(identity)
    if pending is not None:
        await pending.wait()
        return await operation(c, uid, key, *args, scope)
    _creating[identity] = asyncio.Event()
    try:
        return await operation(c, uid, key, *args, scope)
    finally:
        _creating.pop(identity).set()


async def order_in(c, uid, key, data, scope="order"):
    return await _single_writer(_order_in, c, uid, scope, key, data)


async def _order_in(c, uid, key, data, scope):
    from subscriptions import plan, ensure_subscription

    old, args = await replay(c, uid, scope, key, data)
    if old:
        return await one(c, "select * from orders where id=:id", id=old)
    if "subscription_id" in data:
        s = await one(
            c, "select * from subscriptions where id=:id", id=data["subscription_id"]
        )
        require(s and s["user_id"] == uid, 403)
        t = await plan(c, s["tariff_id"])
        require(
            t["product_id"] == s["product_id"]
            and minor(data["amount"]) == t["amount_minor"],
            422,
        )
    else:
        t = await plan(c, data["tariff_id"])
        s = await ensure_subscription(c, uid, t)
    order = await one(
        c,
        """insert into orders(id,user_id,product_id,tariff_id,subscription_id,name,version,period_days,amount_minor,currency,plan_max_devices,plan_features,plan_months)
 values(:id,:u,:product_id,:tariff,:sid,:name,:version,:period_days,:amount_minor,:currency,:max_devices,:features,:duration_months) returning *""",
        **{
            k: t[k]
            for k in (
                "product_id",
                "name",
                "version",
                "max_devices",
                "features",
                "duration_months",
                "period_days",
                "amount_minor",
                "currency",
            )
        },
        id=uuid4(),
        u=uid,
        tariff=t["id"],
        sid=s["id"],
    )
    await remember(c, args, order["id"])
    return order


async def attempt(c, uid, key, oid, registry, scope="attempt"):
    return await _single_writer(_attempt, c, uid, scope, key, oid, registry)


async def _attempt(c, uid, key, oid, registry, scope):
    old, args = await replay(c, uid, scope, key, {"id": str(oid)})
    if old:
        return await one(c, "select * from payments where id=:id", id=int(old)), None
    o = await one(c, "select * from orders where id=:id for update", id=oid)
    require(o and o["user_id"] == uid, 404)
    require(o["status"] in ("CREATED", "CANCELLED"))
    product = await one(
        c,
        "select * from products where id=:id and active for share",
        id=o["product_id"],
    )
    require(product, 409)
    await lock(c, f"sub:{uid}:{o['product_id']}")
    conflict = await one(
        c,
        """select 1 from subscriptions where user_id=:user_id and product_id=:product_id and status='ACTIVE'
    and (id<>:subscription_id or not verified) limit 1""",
        **o,
    )
    require(not conflict)
    bank = registry(product["provider"])
    p = await one(
        c,
        """insert into payments(subscription_id,user_id,amount,status,created_at,order_id,provider,provider_account_id,
 merchant_order_ref,provider_idempotency_key,amount_minor,state,next_check)
 values(:subscription_id,:user_id,cast(:amount_minor as bigint) / 100.0,'PENDING',now(),:id,:provider,:account,:ref,:op,:amount_minor,'INIT_PENDING',now()+interval '2 minutes') returning *""",
        **o,
        provider=product["provider"],
        account=bank.account,
        ref=uuid4().hex,
        op=uuid4(),
    )
    await run(
        c,
        "update orders set status='PAYMENT_PENDING',updated_at=now() where id=:id",
        id=oid,
    )
    await remember(c, args, p["id"])
    return p, bank


async def locked(c, p):
    o = await one(c, "select * from orders where id=:id for update", id=p["order_id"])
    row = await one(c, "select * from payments where id=:id for update", id=p["id"])
    return o, row


async def incident(c, kind, ref):
    await run(
        c,
        "insert into incidents(kind,resource) values(:k,:id) on conflict do nothing",
        k=kind,
        id=str(ref),
    )


async def grant(c, o, p):
    await lock(c, f"sub:{o['user_id']}:{o['product_id']}")
    s = await one(
        c,
        "select *,clock_timestamp() as stamp from subscriptions where id=:i for update",
        i=o["subscription_id"],
    )
    existing = await one(
        c, "select payment_id from applied_entitlements where order_id=:i", i=o["id"]
    )
    if existing or o["status"] in ("PAID", "REFUNDED", "PARTIAL", "REFUND_PENDING"):
        await emit(c, "payment.succeeded", o, p, duplicate_order=True)
        await incident(c, "double_payment", p["id"])
        await financial_status(c, o)
        return
    await run(
        c, "update orders set status='PAID',updated_at=now() where id=:id", id=o["id"]
    )
    await emit(c, "payment.succeeded", o, p)
    other = await one(
        c,
        """select id from subscriptions where user_id=:u and product_id=:p and status='ACTIVE' and id<>:id for update""",
        u=o["user_id"],
        p=o["product_id"],
        id=s["id"],
    )
    if other or (s["status"] == "ACTIVE" and not s["verified"]):
        await incident(c, "plan_conflict", p["id"])
        return
    now = s["stamp"]
    renew = s["status"] == "ACTIVE" and s["end_date"] and s["end_date"] > now
    end = (s["end_date"] if renew else now) + timedelta(days=o["period_days"])
    await run(
        c,
        """insert into applied_entitlements(payment_id,order_id,subscription_id,through_at,effective_start,effective_end) values(:p,:o,:s,:e,:begin,:e)""",
        p=p["id"],
        o=o["id"],
        s=s["id"],
        e=end,
        begin=s["end_date"] if renew else now,
    )
    await run(
        c,
        """update subscriptions set status='ACTIVE',verified=true,start_date=:start,end_date=:end,updated_at=now() where id=:id""",
        start=s["start_date"] if renew else now,
        end=end,
        id=s["id"],
    )
    await emit(
        c,
        "subscription.renewed" if renew else "subscription.activated",
        o,
        p,
        status="ACTIVE",
        ends_at=end.isoformat(),
    )


async def apply(c, p, fact):
    o, p = await locked(c, p)
    require(
        fact.account == p["provider_account_id"]
        and fact.ref == p["merchant_order_ref"]
        and fact.amount == p["amount_minor"]
        and fact.currency == p["currency"]
        and fact.external
        and p["provider_payment_id"] in (None, fact.external),
        422,
    )
    if (
        fact.state == "PENDING"
        and p["state"] in ("INIT_PENDING", "PENDING", "UNKNOWN")
        and getattr(fact, "url", None)
    ):
        await run(
            c,
            "update payments set redirect_url=:url where id=:id",
            id=p["id"],
            url=fact.url,
        )
    if not transition(p["state"], fact.state):
        return
    p = await one(
        c,
        """update payments set state=:state,provider_status=:raw,provider_payment_id=:ext,
 yookassa_payment_id=case when provider='yookassa' then :ext else null end,
 paid_at=case when :paid then now() else paid_at end,
 status=cast(:legacy as paymentstatus),updated_at=now(),next_check=case when :terminal then null else now()+interval '5 minutes' end
 where id=:id returning *""",
        id=p["id"],
        state=fact.state,
        raw=fact.raw,
        ext=fact.external,
        paid=fact.state == "SUCCEEDED",
        terminal=fact.state in ("SUCCEEDED", "FAILED", "CANCELLED"),
        legacy={
            "SUCCEEDED": "SUCCEEDED",
            "CANCELLED": "CANCELLED",
            "FAILED": "CANCELLED",
        }.get(fact.state, "PENDING"),
    )
    if fact.state == "SUCCEEDED":
        await grant(c, o, p)
    elif fact.state in ("FAILED", "CANCELLED"):
        await run(
            c,
            "update orders set status='CANCELLED',updated_at=now() where id=:id and status='PAYMENT_PENDING'",
            id=o["id"],
        )
        await emit(c, "payment.failed", o, p)


async def initiate(p, bank):
    if bank is None:
        return p
    try:
        result = await bank.create_payment(p)
    except Exception as exc:
        # Even a transport rejection can be ambiguous. Do not retry Init.
        error = (
            type(exc).__name__
            if type(exc).__name__ in ("Temporary", "Review", "Rejected", "TimeoutError")
            else "InvalidResponse"
        )
        result = None
    async with engine.begin() as c:
        _, current = await locked(c, p)
        if not result:
            if current["state"] == "INIT_PENDING":
                await incident(c, "init_" + error, p["id"])
            await run(
                c,
                "update payments set state='UNKNOWN',next_check=now(),updated_at=now() where id=:id and state='INIT_PENDING'",
                id=p["id"],
            )
        else:
            require(current["provider_payment_id"] in (None, result.external), 422)
            await run(
                c,
                """update payments set provider_payment_id=:ext, yookassa_payment_id=case when provider='yookassa' then :ext else null end,
        redirect_url=:url, state=case when state='INIT_PENDING' then 'PENDING' else state end,updated_at=now() where id=:id""",
                ext=result.external,
                url=result.url,
                id=p["id"],
            )
        return await one(c, "select * from payments where id=:id", id=p["id"])


# Coalesce local contention before entering the inbox transaction. The
# database still counts every delivery and arbitrates between processes.
_inbox_locks = WeakValueDictionary()


async def accept(provider, account, hook):
    from intake import take

    args = dict(p=provider, a=account, e=hook["external"], k=digest(hook))
    priority = provider == "tbank" or hook["kind"] == "refund"
    if not priority:
        async with engine.connect() as c:
            priority = bool(
                await one(
                    c,
                    "select id from payments where provider=:p and provider_account_id=:a and provider_payment_id=:e",
                    **args,
                )
            )
    require(await take(f"hook.{provider}.{priority}", 80 if priority else 12), 429)
    identity = (asyncio.get_running_loop(), provider, account, args["k"])
    gate = _inbox_locks.setdefault(identity, asyncio.Lock())
    async with gate, engine.begin() as c:
        duplicate = await one(
            c,
            "update webhook_inbox set duplicates=duplicates+1 where provider=:p and account=:a and dedup_key=:k returning *",
            **args,
        )
        if duplicate:
            return duplicate
        await lock(c, f"queue:{provider}:{priority}")
        saved = await one(
            c,
            "select id from webhook_inbox where provider=:p and account=:a and dedup_key=:k",
            **args,
        )
        if not saved:
            backlog = await one(
                c,
                "select count(*) n from webhook_inbox where provider=:p and priority=:priority and status='NEW'",
                p=provider,
                priority=priority,
            )
            require(backlog["n"] < (2000 if priority else 200), 503)
        return await one(
            c,
            """insert into webhook_inbox(provider,account,dedup_key,external_id,kind,expected_ref,expected_amount,event,priority)
    values(:p,:a,:k,:e,:t,:ref,:n,:event,:priority) on conflict(provider,account,dedup_key) do update set duplicates=webhook_inbox.duplicates+1 returning *""",
            priority=priority,
            p=provider,
            a=account,
            k=digest(hook),
            e=hook["external"],
            t=hook["kind"],
            ref=hook.get("ref"),
            n=hook.get("amount"),
            event=hook.get("event"),
        )


async def process(row, bank):
    require(bank.account == row["account"])
    if row["kind"] == "refund":
        from refunds import notification

        return await notification(row, bank)
    if row["provider"] == "tbank" and row["event"] in ("PARTIAL_REFUNDED", "REFUNDED"):
        from refunds import bank_alert

        return await bank_alert(row, bank)
    fact = await bank.get_payment(row["external_id"])
    require(fact.external == row["external_id"], 422)
    require(
        row["expected_ref"] in (None, fact.ref)
        and row["expected_amount"] in (None, fact.amount),
        422,
    )
    async with engine.begin() as c:
        hook = await one(
            c, "select * from webhook_inbox where id=:id for update", id=row["id"]
        )
        if hook["status"] == "DONE":
            return
        p = await one(
            c,
            """select * from payments where provider=:p and provider_account_id=:a and merchant_order_ref=:ref""",
            p=row["provider"],
            a=row["account"],
            ref=fact.ref,
        )
        require(p, 404)
        await apply(c, p, fact)
        await run(
            c,
            "update webhook_inbox set status='DONE',processed_at=now(),next_check=null where id=:i",
            i=row["id"],
        )


async def financial_status(c, o):
    totals = await one(
        c,
        """select sum(p.amount_minor) paid,coalesce(sum((select sum(amount_minor) from refunds where payment_id=p.id and status='SUCCEEDED')),0) refunded from payments p where order_id=:id and state='SUCCEEDED'""",
        id=o["id"],
    )
    paid, returned = totals["paid"], totals["refunded"]
    net = paid - returned
    state = "REFUNDED" if not net else "PARTIAL" if net < o["amount_minor"] else "PAID"
    await run(
        c,
        "update orders set status=:state,updated_at=now() where id=:id",
        state=state,
        id=o["id"],
    )
