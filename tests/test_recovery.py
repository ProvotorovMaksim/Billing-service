import asyncio
import pytest
import ledger, jobs, providers
from tests.test_contract import web
from tests.test_reliability import Bank, query, counts
from pydantic import SecretStr


@pytest.mark.parametrize(
    "state,action", [("PENDING", "continue_payment"), ("SUCCEEDED", "paid")]
)
async def test_lost_response(web, monkeypatch, state, action):
    b = Bank()
    b.timeout = True
    monkeypatch.setitem(providers.banks, "yookassa", b)

    async def buy():
        return await web.post(
            "/payments",
            headers={"Idempotency-Key": "a"},
            json={"user_id": 2, "tariff_id": 1},
        )

    first = await buy()
    assert first.status_code == 202 and first.json()["next_action"] == "reconciling"
    b.fact.state = state
    b.fact.url = "https://yookassa.ru/order"
    row = await ledger.accept("yookassa", "test", dict(kind="payment", external="1"))
    await asyncio.gather(jobs.check("payments", lambda _: b), ledger.process(row, b))
    retry = await buy()
    assert retry.status_code == 200 and b.calls == 1
    status = (await web.get("/api/v2/payments/1")).json()
    assert status["next_action"] == action
    assert (await counts())["a"] == int(state == "SUCCEEDED")
    assert await query("select status from webhook_inbox") == {"status": "DONE"}
    if state == "PENDING":
        assert retry.json()["redirect_url"] == b.fact.url
    else:
        assert retry.json()["redirect_url"] is None


async def test_closed_before_retry(web, monkeypatch):
    b = Bank()
    b.timeout = True
    monkeypatch.setitem(providers.banks, "tbank", b)
    await query("update products set provider='tbank' returning id")
    web.headers["Idempotency-Key"] = "first"
    oid = (await web.post("/api/v2/orders", json={"tariff_id": 1})).json()["id"]
    url = "/api/v2/orders/" + oid + "/payments"
    await web.post(url)
    b.fact.state = "PENDING"
    await jobs.check("payments", lambda _: b)
    assert (await web.post(url)).json()["next_action"] == "await_bank_closure"
    web.headers["Idempotency-Key"] = "second"
    assert (await web.post(url)).status_code == 409
    await query("update payments set checks=20,next_check=now() returning id")
    await jobs.check("payments", lambda _: b)
    assert (await web.get("/api/v2/payments/1")).json()[
        "next_action"
    ] == "contact_support"
    b.fact.state = "CANCELLED"
    await ledger.process(
        await ledger.accept("tbank", "test", dict(kind="payment", external="1")), b
    )
    assert (await web.get("/api/v2/payments/1")).json()["next_action"] == "retry_order"
    assert b.calls == 1
    b.timeout = False
    assert (await web.post(url)).json()["id"] == 2 and b.calls == 2


def test_links():
    y = providers.Yoo(None, "test", SecretStr("mock"))
    d = dict(
        test=True,
        status="pending",
        recipient={"account_id": "test"},
        id="ext",
        metadata={"attempt": "a"},
        amount={"value": "1.00", "currency": "RUB"},
        confirmation={
            "type": "redirect",
            "confirmation_url": "https://yoomoney.ru/pay",
        },
    )
    assert y.normalize(d).url == "https://yoomoney.ru/pay"
    d["confirmation"]["confirmation_url"] = "https://yoomoney.ru.evil.example/pay"
    assert y.normalize(d).url is None
