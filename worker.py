"""One loop per process. SIGTERM drains the current operation."""

import asyncio, signal, sys, json
import events, providers, jobs
from db_provider import engine
from settings import validate


async def work(role):
    validate()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    broker = events.producer() if role == "publish" else None
    http = providers.configure() if role == "reconcile" else None
    print(json.dumps(dict(role=role, status="started")), flush=True)
    try:
        while not stop.is_set():
            try:
                if role == "publish":
                    busy = await events.publish(broker)
                elif role == "expire":
                    busy = await jobs.expire()
                else:
                    busy = False
                    for table in ("webhook_inbox", "payments", "refunds"):
                        if stop.is_set():
                            break
                        if table == "webhook_inbox":
                            for priority in (True, False):
                                busy |= await jobs.check(
                                    table, providers.registry, priority
                                )
                        else:
                            busy |= await jobs.check(table, providers.registry)
            except Exception as exc:
                print(json.dumps(dict(role=role, error=type(exc).__name__)), flush=True)
                busy = False
            if not busy:
                try:
                    await asyncio.wait_for(stop.wait(), 1)
                except TimeoutError:
                    pass
    finally:
        if broker is not None:
            await asyncio.to_thread(broker.flush, 10)
        await providers.close(http)
        await engine.dispose()
        print(json.dumps(dict(role=role, status="stopped")), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] not in (["publish"], ["expire"], ["reconcile"]):
        raise SystemExit("publish | expire | reconcile")
    asyncio.run(work(sys.argv[1]))
