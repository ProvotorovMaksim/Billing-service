import time, json, jwt, httpx, pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from access_v4 import KeySet
from fastapi import HTTPException
from main import app
from tests.test_reliability import query, pay, Bank
from subscriptions import entitlement
from models import Actor


async def test_terms_snapshot(database):
    await query("update tariffs set max_devices=3 returning id")
    await pay(Bank(), "terms")
    await query("update tariffs set max_devices=8 returning id")
    result = await entitlement(1, 2, Actor(None, "service"))
    assert result["max_devices"] == 3 and result["aggregate_version"] == 1
    with pytest.raises(HTTPException):
        Actor(2, "service").owns(2)


async def test_v4(database, monkeypatch):
    import auth

    issuer = "https://identity.test"
    ks = KeySet(issuer)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    calls = []

    def fetch():
        calls.append(1)
        return [
            dict(
                {
                    field: value
                    for field, value in json.loads(
                        jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())
                    ).items()
                    if field in ("kty", "n", "e")
                },
                kid="one",
                use="sig",
                alg="RS256",
            )
        ]

    monkeypatch.setattr(ks, "fetch", fetch)
    monkeypatch.setattr(auth, "keys", lambda: ks)
    monkeypatch.setenv("AUTH_PROFILE", "v4")

    def bearer(kid="one", typ="at+jwt", **overrides):
        now = int(time.time())
        a = dict(
            sub="2",
            token_kind="delegated_user",
            client_id="e-commerce",
            act={"sub": "svc:e-commerce"},
            aud="billing",
            iss=issuer,
            jti="test",
            scope="billing:orders:create",
            products=[1],
            iat=now,
            exp=now + 120,
        )
        return "Bearer " + jwt.encode(
            {**a, **overrides}, key, algorithm="RS256", headers={"kid": kid, "typ": typ}
        )

    async with httpx.AsyncClient(
        base_url="https://billing.test", transport=httpx.ASGITransport(app=app)
    ) as h:

        async def post(**kw):
            return await h.post(
                "/api/v2/orders",
                headers={"Authorization": bearer(**kw), "Idempotency-Key": "v4"},
                json={"tariff_id": 1},
            )

        assert (await post()).status_code == 200
        for bad in [
            dict(aud="other"),
            dict(aud=["billing", "other"]),
            dict(role="admin"),
            dict(sub="02"),
            dict(iss="other"),
            dict(typ="JWT"),
            dict(exp=0),
            dict(kid="two"),
            dict(kid="three"),
            dict(act={}),
        ]:
            assert (await post(**bad)).status_code == 401
        assert len(calls) == 1
        for bad in [dict(scope="billing:payments:read"), dict(products=[2])]:
            assert (await post(**bad)).status_code == 403
        assert (await query("select count(*) n from orders"))["n"] == 1
        monkeypatch.setenv("REVOKED_KIDS", "one")
        assert (await post()).status_code == 401
