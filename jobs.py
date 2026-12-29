from db_provider import engine, one, run
from ledger import process, apply, incident
from events import emit
from models import require


async def expire():
    async with engine.begin() as c:
        s = await one(
            c,
            """update subscriptions set status='EXPIRED',updated_at=now() where id=(
    select id from subscriptions where verified and status='ACTIVE' and end_date<=now() order by end_date limit 1 for update skip locked)
    returning *""",
        )
        if not s:
            return False
        r = await one(
            c,
            """select o.*,p.id as pid,p.provider from applied_entitlements a join orders o on o.id=a.order_id
    join payments p on p.id=a.payment_id where a.subscription_id=:id and a.revoked_at is null order by a.effective_end desc limit 1""",
            id=s["id"],
        )
        if r:
            await emit(
                c,
                "subscription.expired",
                r,
                dict(id=r["pid"], provider=r["provider"]),
                status="EXPIRED",
                ends_at=s["end_date"].isoformat(),
            )
        else:
            await incident(c, "expiry_missing_payment", s["id"])
        return True


async def check(table, registry, priority=None):
    lane = ""
    if table == "webhook_inbox" and priority is not None:
        lane = "and priority" if priority else "and not priority"

    count = {"payments": "checks", "webhook_inbox": "attempts", "refunds": "checks"}[
        table
    ]
    async with engine.begin() as c:
        r = await one(
            c,
            f"""update {table} set {count}={count}+1,next_check=now()+make_interval(secs=>60+least(3600,2^least({count},12))+random())
    where id=(select id from {table} where next_check<=now() {lane} order by next_check limit 1 for update skip locked) returning *""",
        )
        if not r:
            return False
        if r[count] > 20:
            if table == "webhook_inbox":
                await run(
                    c,
                    "update webhook_inbox set status='QUARANTINE' where id=:id",
                    id=r["id"],
                )
            await incident(c, table + "_review", r["id"])
            await run(c, f"update {table} set next_check=null where id=:id", id=r["id"])
            return True
    try:
        if table == "webhook_inbox":
            from intake import take

            if not await take(
                f"verify.{r['provider']}.{r['priority']}", 10 if r["priority"] else 2
            ):
                async with engine.begin() as c:
                    await run(
                        c,
                        "update webhook_inbox set attempts=attempts-1,next_check=now()+interval '2 seconds' where id=:id and status='NEW'",
                        id=r["id"],
                    )
                return False
            await process(r, registry(r["provider"]))
        elif table == "refunds":
            from refunds import reconcile

            await reconcile(r, registry)
        else:
            bank = registry(r["provider"])
            require(bank.account == r["provider_account_id"])
            fact = (
                await bank.get_payment(r["provider_payment_id"])
                if r["provider_payment_id"]
                else await bank.reconcile_order(r)
            )
            async with engine.begin() as c:
                await apply(c, r, fact)
    except Exception as exc:
        import json

        print(
            json.dumps(
                dict(
                    queue=table,
                    resource=str(r["id"]),
                    attempt=r[count],
                    error=type(exc).__name__,
                )
            ),
            flush=True,
        )
        async with engine.begin() as c:
            if table == "webhook_inbox":
                await run(
                    c,
                    "update webhook_inbox set last_error='verification' where id=:id and status='NEW'",
                    id=r["id"],
                )
            if r[count] >= 3:
                await incident(c, table + "_verification", r["id"])
    return True
