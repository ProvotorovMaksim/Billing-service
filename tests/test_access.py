import time, jwt, httpx
from cryptography.hazmat.primitives.asymmetric import rsa
import json
from access_v4 import KeySet, _keys
from main import app


async def test_auth(database, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer = "https://test.identity"
    monkeypatch.setenv("JWT_ISSUER", issuer)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk = {k: jwk[k] for k in ("kty", "n", "e")}
    _keys.cache_clear()
    monkeypatch.setattr(KeySet, "fetch", lambda self: [
        dict(jwk, kid="one", alg="RS256", use="sig")
    ])
    monkeypatch.setenv("JWT_AUDIENCE", "billing")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://test"
    ) as h:
        assert (await h.get("/health/ready")).status_code == 200
        assert (await h.get("/tariffs/")).json()[0]["price"] == 123.45
        body = {"user_id": 1, "tariff_id": 1}
        h.headers["X-User-Id"] = "1"
        assert (await h.post("/subscriptions/", json=body)).status_code == 401
        for aud, exp, code in [
            ("other", 60, 401),
            ("billing", -60, 401),
            ("billing", 60, 201),
        ]:
            h.headers["Authorization"] = "Bearer " + jwt.encode(
                dict(sub="1", aud=aud, iss=issuer, exp=int(time.time()) + exp,
                     iat=int(time.time()), jti="example", client_id="e-commerce",
                     scope="billing:orders:create billing:subscriptions:read",
                     token_kind="user", products=[1]),
                key,
                algorithm="RS256", headers={"kid": "one", "typ": "at+jwt"},
            )
            assert (await h.post("/subscriptions/", json=body)).status_code == code
        assert (
            await h.post("/subscriptions/", json={**body, "user_id": 2})
        ).status_code == 403
        assert (await h.get("/subscriptions/user/1")).status_code == 404
        assert (await h.get("/api/v2/entitlements/1/1")).status_code == 403
