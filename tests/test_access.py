import os, time, jwt, httpx
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from main import app


async def test_auth(database, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setenv(
        "JWT_PUBLIC_KEY",
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        .decode(),
    )
    monkeypatch.setenv("JWT_ISSUER", "test")
    monkeypatch.setenv("JWT_AUDIENCE", "billing")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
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
                dict(sub="1", aud=aud, iss="test", exp=int(time.time()) + exp),
                key,
                algorithm="RS256",
            )
            assert (await h.post("/subscriptions/", json=body)).status_code == code
        assert (
            await h.post("/subscriptions/", json={**body, "user_id": 2})
        ).status_code == 403
        assert (await h.get("/subscriptions/user/1")).status_code == 404
        assert (await h.get("/api/v2/entitlements/1/1")).status_code == 403
