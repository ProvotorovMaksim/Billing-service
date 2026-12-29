import asyncio, httpx
from main import app
from tests.test_reliability import query, order, start, Bank
from providers import banks, Yoo
from pydantic import SecretStr
import jobs
from db_provider import engine


async def test_ingress(database, monkeypatch):
    b = Bank()
    await start(b, await order())
    monkeypatch.setitem(banks, "yookassa", Yoo(None, "test", SecretStr("mock")))
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.1")

    async def send(peer, xff, extra=None):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(peer, 1)),
            base_url="http://test",
        ) as h:
            return (
                await h.post(
                    "/webhook",
                    headers={"X-Forwarded-For": xff},
                    json=dict(
                        type="notification",
                        event="payment.succeeded",
                        object={"id": "1"},
                        extra=extra,
                    ),
                )
            ).status_code

    valid = "185.71.76.10"
    proxy = "10.0.0.1"
    codes = await asyncio.gather(
        *(send("192.0.2.1", valid) for _ in range(100)), send(proxy, valid)
    )
    assert codes == [403] * 100 + [200]
    assert await send(proxy, valid + ", 1.1.1.1") == 403
    assert await send(proxy, valid, [[]] * 129) == 422
    assert await query("select count(*) n from webhook_inbox") == dict(n=1)
    await engine.dispose()
    assert await jobs.check("webhook_inbox", lambda _: b, True)
    assert await query("select status from webhook_inbox") == dict(status="DONE")
    assert await query("select count(*) n from applied_entitlements") == dict(n=1)


async def test_backpressure(database, monkeypatch):
    await start(Bank(), await order())
    monkeypatch.setitem(banks, "yookassa", Yoo(None, "test", SecretStr("mock")))
    await query(
        """with rows as (insert into webhook_inbox(provider,account,dedup_key,external_id,kind) select 'yookassa','test',i::text,i::text,'payment' from generate_series(3,202) i returning id) select count(*) n from rows"""
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("77.75.156.11", 1)),
        base_url="http://test",
    ) as h:

        async def send(id):
            return (
                await h.post(
                    "/webhook",
                    json=dict(
                        type="notification",
                        event="payment.succeeded",
                        object={"id": id},
                    ),
                )
            ).status_code

        assert await send("unknown") == 503
        assert await send("1") == 200
    assert await query("select count(*) n from webhook_inbox where priority") == dict(
        n=1
    )
    await query(
        "update webhook_inbox set attempts=20 where external_id='1' returning id"
    )
    assert await jobs.check("webhook_inbox", lambda _: None, True)
    assert await query("select status from webhook_inbox where priority") == dict(
        status="QUARANTINE"
    )
