import os
from urllib.parse import urlsplit
import pytest
from db_provider import engine, run


@pytest.fixture
async def database():
    url = urlsplit(os.environ["DATABASE_URL"])
    assert url.path == "/billing_test" and os.environ.get("BILLING_TEST") == "yes"
    async with engine.begin() as c:
        await run(
            c,
            "TRUNCATE products,budgets,subscription_cursor,api_keys,webhook_inbox,outbox_events,incidents,consumer_inbox,quarantine,admin_grants,admin_audit RESTART IDENTITY CASCADE",
        )
        await run(c, "insert into products(code,name) values('legacy','Legacy')")
        await run(
            c,
            "insert into tariffs(name,product_id,amount_minor,price,period_days,description,created_at) values('plan',1,12345,123.45,30,'plan',now())",
        )
    yield
    await engine.dispose()


@pytest.fixture
async def web(database, monkeypatch):
    import httpx
    from main import app
    from auth import authenticate
    from models import Actor

    monkeypatch.setitem(
        app.dependency_overrides, authenticate, lambda: Actor(2, "user")
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("185.71.76.1", 1234)),
        base_url="http://test",
    ) as h:
        yield h
