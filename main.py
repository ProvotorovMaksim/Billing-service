from settings import validate_auth
from access_v4 import keys
from starlette.concurrency import run_in_threadpool
from fastapi import Depends
from auth import authenticate
from models import require
import providers
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from contextlib import asynccontextmanager
from db_provider import engine, one
import tariffs, subscriptions, payments


@asynccontextmanager
async def lifespan(app):
    validate_auth()
    http = providers.configure()
    try:
        yield
    finally:
        await providers.close(http)
        await engine.dispose()


app = FastAPI(lifespan=lifespan, debug=False)
for router in (tariffs.router, subscriptions.router, payments.router):
    app.include_router(router)


@app.exception_handler(RequestValidationError)
async def bad(request: Request, exc):
    return JSONResponse({"detail": "Invalid request"}, 422)


@app.exception_handler(SQLAlchemyError)
async def db_error(request: Request, exc):
    return JSONResponse(
        {"detail": "Conflict" if isinstance(exc, IntegrityError) else "Unavailable"},
        409 if isinstance(exc, IntegrityError) else 503,
    )


@app.get("/")
@app.get("/health/live")
async def live():
    return {"status": "running"}


@app.get("/health/ready")
async def ready():
    await run_in_threadpool(keys().get)
    async with engine.connect() as c:
        if await one(
            c,
            """select version_num from alembic_version
               where version_num in ('bill_eligibility','bill_admin_controls','admin_grant_binding')""",
        ):
            return {"status": "ready"}
    return JSONResponse({"status": "migrating"}, 503)


@app.get("/internal/metrics")
async def metrics(actor=Depends(authenticate)):
    require(actor.role in ("service", "admin"), 403)
    async with engine.connect() as c:
        return await one(
            c,
            """select
    (select count(*) from payments where state in ('PENDING','UNKNOWN','INIT_PENDING','AUTHORIZED')) pending,
    (select extract(epoch from now()-min(created_at)) from payments where state in ('PENDING','UNKNOWN','INIT_PENDING','AUTHORIZED')) pending_seconds,
    (select extract(epoch from now()-min(created_at)) from payments where state='UNKNOWN') unknown_seconds,
    (select count(*) from incidents) discrepancies,(select coalesce(sum(denied),0) from budgets) rate_denials,(select count(*) from webhook_inbox where status='QUARANTINE') webhook_quarantine,
    (select count(*) from webhook_inbox where status='NEW') inbox_backlog,
    (select count(*) from webhook_inbox where last_error is not null) verification_errors,
    (select coalesce(sum(duplicates),0) from webhook_inbox) duplicates,
    (select count(*) from outbox_events where published_at is null) backlog,
    (select extract(epoch from now()-min(created_at)) from outbox_events where published_at is null) oldest_seconds,
    (select coalesce(sum(greatest(0,attempts-1)),0) from outbox_events) retries,
    (select extract(epoch from max(published_at-created_at)) from outbox_events) max_delivery_seconds,
    (select count(*) from refunds where status in ('FAILED','UNKNOWN')) refund_issues,
    (select count(*) from subscriptions where status='ACTIVE' and (not verified or end_date<=now() or end_date is null)) drift""",
        )
