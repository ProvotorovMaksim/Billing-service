from tests.test_contract import web
from tests.test_reliability import query, pay, Bank
from models import Actor
from main import app
from auth import authenticate


async def test_products(web, monkeypatch):
    await pay(Bank(), "a")
    await query(
        "insert into products(code,name) values('second','Second') returning id"
    )
    monkeypatch.setitem(
        app.dependency_overrides, authenticate, lambda: Actor(3, "admin")
    )
    data = dict(name="Standard", price="1.23", period_days=1, description="test")
    for product in (1, 2):
        data["product_id"] = product
        assert (await web.post("/tariffs/", json=data)).status_code == 201
        assert (await web.post("/tariffs/", json=data)).status_code == 409
    assert {x["product_id"] for x in (await web.get("/tariffs")).json()} == {1}
    assert [
        x["product_id"] for x in (await web.get("/tariffs/?product_id=2")).json()
    ] == [2]
    assert await query("select tariff_id from subscriptions") == dict(tariff_id=1)
