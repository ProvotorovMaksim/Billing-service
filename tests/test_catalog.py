from datetime import datetime, timedelta, timezone
from uuid import uuid4

from tests.test_reliability import query, pay, Bank
from models import Actor
from main import app
from auth import authenticate
from db_provider import engine
import admin_control
from schemas import Tariff


async def admin_for(data):
    grant_id = uuid4()
    params = admin_control.tariff_params(Tariff.model_validate(data))
    jti = "tariff-test-" + str(grant_id)
    async with engine.begin() as c:
        await admin_control.issue(
            c,
            grant_id=str(grant_id), operator_id=3, token_jti=jti,
            capability="tariffs:write",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            approval_ref="ticket-catalog-test", created_by=99,
            operation="tariff.create", resource=str(data["product_id"]),
            params_sha256=params,
        )
    return Actor(
        3, "admin", "admin", "operations",
        frozenset({"billing:tariffs:write"}), frozenset({1, 2}),
        str(grant_id), jti, "tariff.create", str(data["product_id"]), params,
        datetime.now(timezone.utc) + timedelta(minutes=2),
    )


async def test_products(web, monkeypatch):
    await pay(Bank(), "a")
    await query(
        "insert into products(code,name) values('second','Second') returning id"
    )
    current = {"actor": None}
    monkeypatch.setitem(app.dependency_overrides, authenticate, lambda: current["actor"])
    data = dict(name="Standard", price="1.23", period_days=1, description="test")
    for product in (1, 2):
        data["product_id"] = product
        current["actor"] = await admin_for(data)
        headers = {"Idempotency-Key": "tariff-" + str(product) + "-1"}
        assert (await web.post("/tariffs/", json=data, headers=headers)).status_code == 201
        current["actor"] = await admin_for(data)
        assert (await web.post("/tariffs/", json=data, headers={"Idempotency-Key": headers["Idempotency-Key"] + "-2"})).status_code == 409
    assert {x["product_id"] for x in (await web.get("/tariffs")).json()} == {1}
    assert [
        x["product_id"] for x in (await web.get("/tariffs/?product_id=2")).json()
    ] == [2]
    assert await query("select tariff_id from subscriptions") == dict(tariff_id=1)
