"""One loop per process. SIGTERM drains the current operation."""

import asyncio, signal, sys, json
import events
from db_provider import engine, one
from settings import validate


async def dependencies(broker):
    async with engine.connect() as c:
        version = await one(c, "select min(version_num) as version_num from alembic_version having count(*)=1")
        # Workers must not run against a schema older than the current
        # security-control head.  ``bill_eligibility`` is retained as a
        # compatibility head for databases created before admin controls were
        # introduced; the current grant-binding migration extends that head.
        if not version or version["version_num"] not in {
            "bill_eligibility", "bill_admin_controls", "admin_grant_binding"
        }:
            raise RuntimeError("Migration pending")
    if broker is not None:
        metadata = await asyncio.to_thread(broker.list_topics, timeout=5)
        if not metadata.brokers:
            raise RuntimeError("Broker unavailable")


async def pause(stop, delay):
    try:
        await asyncio.wait_for(stop.wait(), delay)
    except TimeoutError:
        pass


async def run_loop(role, stop, broker, step):
    ready = False
    failures = 0
    while not stop.is_set():
        delay = 1
        try:
            if not ready:
                await asyncio.wait_for(dependencies(broker), 15)
                if stop.is_set():
                    break
                ready = True
                print(json.dumps(dict(role=role, status="ready")), flush=True)
            busy = await step()
            failures = 0
            if busy:
                continue
        except Exception as exc:
            ready = False
            delay = min(30, 2 ** failures)
            failures = min(failures + 1, 5)
            print(json.dumps(dict(role=role, status="unavailable",
                                  error=type(exc).__name__, retry_in=delay)), flush=True)
        await pause(stop, delay)


async def work(role):
    validate()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    broker = events.producer() if role == "publish" else None
    http = None
    if role == "publish":
        async def step():
            return await events.publish(broker)
    elif role == "expire":
        from jobs import expire as step
    else:
        import jobs, providers

        http = providers.configure()

        async def step():
            busy = False
            for table, priority in (("webhook_inbox", True), ("webhook_inbox", False),
                                    ("payments", None), ("refunds", None)):
                if stop.is_set():
                    break
                busy |= await jobs.check(table, providers.registry, priority)
            return busy

    print(json.dumps(dict(role=role, status="started")), flush=True)
    try:
        await run_loop(role, stop, broker, step)
    finally:
        if broker is not None:
            await asyncio.to_thread(broker.flush, 10)
        if role == "reconcile":
            await providers.close(http)
        await engine.dispose()
        print(json.dumps(dict(role=role, status="stopped")), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] not in (["publish"], ["expire"], ["reconcile"]):
        raise SystemExit("publish | expire | reconcile")
    asyncio.run(work(sys.argv[1]))
