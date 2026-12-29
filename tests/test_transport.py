import json
from uuid import uuid4
import httpx, pytest
from pydantic import SecretStr
from fastapi import HTTPException
from providers import Yoo, TBank, token, Review


async def test_yoo_transport(monkeypatch):
    monkeypatch.setenv("RETURN_URL", "https://example.org/back")
    p = dict(
        amount_minor=12345,
        merchant_order_ref="ref",
        provider_idempotency_key=uuid4(),
        provider_payment_id="external",
    )
    r = dict(id=uuid4(), amount_minor=345)

    def serve(req):
        assert req.url.host == "api.yookassa.ru"
        if "refunds" in req.url.path:
            if req.method == "POST":
                assert req.headers["Idempotence-Key"] == str(r["id"])
            return httpx.Response(
                200,
                json=dict(
                    id="ret",
                    payment_id="external",
                    amount=dict(value="3.45", currency="RUB"),
                    status="succeeded",
                ),
            )
        if req.method == "POST":
            assert req.headers["Idempotence-Key"] == str(p["provider_idempotency_key"])
            body = json.loads(req.content)
            assert body["amount"] == dict(value="123.45", currency="RUB") and body[
                "metadata"
            ] == dict(attempt="ref")
        return httpx.Response(
            200,
            json=dict(
                recipient={"account_id": "test"},
                id="external",
                test=True,
                status="succeeded",
                paid=True,
                metadata=dict(attempt="ref"),
                amount=dict(value="123.45", currency="RUB"),
                confirmation=dict(confirmation_url="https://yookassa.ru/pay"),
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as h:
        y = Yoo(h, "test", SecretStr("mock"))
        assert (await y.create_payment(p)).external == "external"
        assert (await y.get_payment("external")).state == "SUCCEEDED"
        assert (await y.refund(p, r)) == await y.get_refund("ret")
        with pytest.raises(HTTPException):
            await y.get_payment("../test")


async def test_tbank_transport(monkeypatch):
    monkeypatch.setenv("TBANK_BEARER", "mock")
    p = dict(
        amount_minor=12345,
        merchant_order_ref="ref",
        provider_idempotency_key=uuid4(),
        provider_payment_id="7",
        returned=0,
    )

    def serve(req):
        assert req.url.host == "securepay.tinkoff.ru"
        b = json.loads(req.content)
        assert b["Token"] == token(b, "mock")
        d = dict(
            Success=True,
            ErrorCode="0",
            TerminalKey="term",
            PaymentId=7,
            OrderId="ref",
            Amount=12345,
            Status="CONFIRMED",
        )
        if req.url.path.endswith("/Init"):
            assert b["Amount"] == 12345 and b["OrderId"] == "ref"
            d.update(PaymentURL="https://securepay.tinkoff.ru/payment")
        elif req.url.path.endswith("/CheckOrder"):
            d.update(Payments=[dict(PaymentId=7)])
        elif req.url.path.endswith("/Cancel"):
            assert b["PaymentId"] == "7"
            d.update(Status="PARTIAL_REFUNDED", OriginalAmount=12345, NewAmount=12000)
        else:
            assert req.url.path.endswith("/GetState")
        return httpx.Response(200, json=d)

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as h:
        t = TBank(h, "term", SecretStr("mock"))
        assert (await t.create_payment(p)).external == "7"
        assert (await t.reconcile_order(p)).state == "SUCCEEDED"
        assert (
            await t.refund(p, dict(amount_minor=345, id=uuid4()))
        ).state == "SUCCEEDED"
        with pytest.raises(Review):
            await t.get_refund("7")
