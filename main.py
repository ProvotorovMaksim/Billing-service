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
    async with engine.connect() as c:
        if await one(
            c,
            "select version_num from alembic_version where version_num='bill_cutover'",
        ):
            return {"status": "ready"}
    return JSONResponse({"status": "migrating"}, 503)
