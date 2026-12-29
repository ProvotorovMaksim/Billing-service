import httpx, pytest
from pydantic import SecretStr
from fastapi import HTTPException
from models import Actor
from providers import Yoo, TBank, Return
from tests.test_reliability import Bank, pay, query
from tests.test_terms import give
import ledger, refunds, jobs


class Lost(Bank):
    calls_refund = 0

    async def refund(self, p, r):
        self.calls_refund += 1
        self.r = r
        raise TimeoutError()


async def test_lookup(database):
    b = Lost()
    p = await pay(b, "a")
    r = await give(b, p)
    assert r["status"] == "UNKNOWN"

    def api(req):
        assert req.method == "GET"
        obj = dict(
            metadata={"billing_refund": str(r["id"])},
            id="ret",
            payment_id="1",
            status="succeeded",
            amount={"value": "123.45", "currency": "RUB"},
        )
        return httpx.Response(
            200, json={"items": [obj]} if req.url.path.endswith("refunds") else obj
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
        y = Yoo(client, "test", SecretStr("mock"))
        await refunds.reconcile(r, lambda _: y)
    assert await query("select status from refunds") == dict(status="SUCCEEDED")
    assert b.calls_refund == 1


async def test_early_return(database):
    class Early(Bank):
        async def refund(self, p, r):
            self.ref = str(r["id"])
            hook = await ledger.accept(
                "yookassa", "test", dict(kind="refund", external="bank")
            )
            await ledger.process(hook, self)
            raise TimeoutError()

        async def get_refund(self, id):
            return Return(id, "1", 12345, "SUCCEEDED", self.ref)

    b = Early()
    assert (await give(b, await pay(b, "a")))["status"] == "SUCCEEDED"
    assert await query("select count(*) n from refund_proofs") == dict(n=1)
    assert await query("select status from webhook_inbox") == dict(status="DONE")


async def test_external(database):
    class External(Bank):
        async def get_refund(self, id):
            return Return(id, "1", 100, "SUCCEEDED")

    b = External()
    await pay(b, "a")
    for ref in ("one", "two", "one"):
        await ledger.process(
            await ledger.accept("yookassa", "test", dict(kind="refund", external=ref)),
            b,
        )
    assert await query("select sum(amount_minor) n from refunds") == dict(n=200)
    assert await query("select status from orders") == dict(status="PARTIAL")


async def test_manual(database, monkeypatch):
    await query("update products set provider='tbank' returning id")
    b = Lost()
    p = await pay(b, "a")
    r = await give(b, p)
    monkeypatch.setenv("TBANK_BEARER", "mock")

    def api(req):
        assert req.url.path.endswith("GetState")
        return httpx.Response(
            200,
            json=dict(
                TerminalKey="test",
                Success=True,
                ErrorCode="0",
                PaymentId="1",
                OrderId=p["merchant_order_ref"],
                Status="REFUNDED",
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
        await query("update refunds set next_check=now() returning id")
        await jobs.check("refunds", lambda _: TBank(client, "test", SecretStr("mock")))
    assert await query("select status from refunds") == dict(status="UNKNOWN")
    data = dict(
        refund_id=r["id"],
        operation="bankref",
        payment_ref="1",
        evidence_sha256="a" * 64,
        amount_minor=12345,
        confirmed=True,
        outcome="SUCCEEDED",
    )
    with pytest.raises(HTTPException):
        await refunds.attest(Actor(1, "admin"), "a", 1, data)
    for _ in range(2):
        assert (await refunds.attest(Actor(3, "admin"), "approval", 1, data))[
            "status"
        ] == "SUCCEEDED"
    assert await query("select source,operator_id from refund_proofs") == dict(
        source="statement", operator_id=3
    )
    assert await query(
        "select count(*) n from outbox_events where event_type='billing.refund.succeeded'"
    ) == dict(n=1)


async def test_ambiguous(database):
    b = Lost()
    await give(b, await pay(b, "a"))

    async def unknown(id):
        return Return(id, "1", 12345, "SUCCEEDED")

    b.get_refund = unknown
    await ledger.process(
        await ledger.accept(
            "yookassa", "test", dict(kind="refund", external="outside")
        ),
        b,
    )
    assert await query("select status from refunds") == dict(status="UNKNOWN")
    assert await query("select refund_review from payments") == dict(refund_review=True)
    assert await query("select status from webhook_inbox") == dict(status="NEW")
    assert await query(
        "select count(*) n from outbox_events where event_type='billing.refund.succeeded'"
    ) == dict(n=0)


async def test_tbank_alert(database):
    await query("update products set provider='tbank' returning id")
    b = Lost()
    p = await pay(b, "a")

    async def state(method, PaymentId):
        assert method == "GetState"
        return dict(
            PaymentId=PaymentId,
            OrderId=p["merchant_order_ref"],
            Status="PARTIAL_REFUNDED",
        )

    b.call = state
    row = await ledger.accept(
        "tbank",
        "test",
        dict(
            kind="payment",
            external="1",
            ref=p["merchant_order_ref"],
            event="PARTIAL_REFUNDED",
        ),
    )
    await ledger.process(row, b)
    assert await query("select refund_review from payments") == dict(refund_review=True)
    with pytest.raises(HTTPException):
        await give(b, p)
    assert b.calls_refund == 0
    assert await query("select count(*) n from refunds") == dict(n=0)
