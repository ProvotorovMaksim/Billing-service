import httpx, pytest
from main import app
from auth import authenticate
from providers import banks, Yoo, TBank, token
from models import Actor
from pydantic import SecretStr
from tests.test_reliability import query, counts, Bank


@pytest.fixture
async def web(database, monkeypatch):
    monkeypatch.setitem(
        app.dependency_overrides, authenticate, lambda: Actor(2, "user")
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("185.71.76.1", 1234)),
        base_url="http://test",
    ) as h:
        yield h


async def test_shims(web, monkeypatch):
    b = Bank()
    monkeypatch.setitem(banks, "yookassa", b)
    monkeypatch.setenv("LEGACY_TOPIC", "payment")
    body = dict(user_id=2, tariff_id=1)
    sid = (await web.post("/subscriptions/", json=body)).json()["id"]
    data = dict(user_id=2, subscription_id=sid, amount="0.01", order_id="mine")
    assert (await web.post("/create/", json=data)).status_code == 422
    data.update(amount="123.45")
    for _ in range(2):
        assert (await web.post("/create/", json=data)).json() == dict(
            order_id="mine", confirmation_url="https://example.org"
        )
    assert b.calls == 1
    import ledger
    from db_provider import engine

    p = await query("select * from payments")
    async with engine.begin() as c:
        await ledger.apply(c, p, b.fact)
    legacy = (await query("select payload from outbox_events where topic='payment'"))[
        "payload"
    ]
    assert legacy["payment_id"] == "1" and legacy["subscription_id"] == sid
    assert (await web.post("/payments", json=body)).status_code == 422
    web.headers["Idempotency-Key"] = "k"
    assert (
        await web.post("/payments", json=dict(**body, promo_code="free"))
    ).status_code == 422
    assert (await web.post("/payments", json=body)).json() == dict(
        payment_id="2", redirect_url="https://example.org", amount=123.45
    )
    assert (
        await web.post(
            "/api/v2/payments/1/refunds", json=dict(amount_minor=1, reason="test")
        )
    ).status_code == 403


async def test_orders(web, monkeypatch):
    b = Bank()
    monkeypatch.setitem(banks, "yookassa", b)
    web.headers["Idempotency-Key"] = "order"
    body = {"tariff_id": 1}
    url = "/api/v2/orders"
    assert (await web.post(url, json=dict(**body, amount=1))).status_code == 422
    o = (await web.post(url, json=body)).json()
    p = (await web.post(url + "/" + o["id"] + "/payments")).json()
    assert p["amount_minor"] == 12345
    monkeypatch.setitem(
        app.dependency_overrides, authenticate, lambda: Actor(3, "user")
    )
    assert (await web.get("/api/v2/payments/1")).status_code == 403
    assert (await web.post(url + "/" + o["id"] + "/payments")).status_code == 404


async def test_hooks(web, monkeypatch):
    monkeypatch.setitem(banks, "yookassa", Yoo(None, "shop", SecretStr("mock")))
    payload = {
        "type": "notification",
        "event": "payment.succeeded",
        "object": {"id": "abc"},
    }
    for path in ["/webhook", "/webhooks/yookassa"]:
        assert (await web.post(path, json=payload)).status_code == 200
    assert await query("select duplicates,status from webhook_inbox") == dict(
        duplicates=1, status="NEW"
    )
    assert (await web.post("/webhook", json={"a": "x" * 65536})).status_code == 413
    monkeypatch.setitem(banks, "tbank", TBank(None, "t", SecretStr("mock")))
    d = dict(
        TerminalKey="t",
        PaymentId="1",
        OrderId="x",
        Status="CONFIRMED",
        Amount=12345,
        Token="bad",
    )
    assert (await web.post("/webhooks/tbank", json=d)).status_code == 403
    d["Token"] = token(d, "mock")
    r = await web.post("/webhooks/tbank", json=d)
    assert r.status_code == 200 and r.content == b"OK"
    assert (await counts())["a"] == 0


async def test_rights(web, monkeypatch):
    from tests.test_reliability import pay

    await pay(Bank(), "a")
    monkeypatch.setitem(
        app.dependency_overrides, authenticate, lambda: Actor(10, "service")
    )
    assert (await web.get("/internal/metrics")).json()["backlog"] == 2
    assert (await web.get("/api/v2/entitlements/1/2")).status_code == 200
    assert (await web.get("/api/v2/entitlements/1/3")).status_code == 404
    await query("update subscriptions set end_date=now() returning id")
    assert (await web.get("/api/v2/entitlements/1/2")).status_code == 404
