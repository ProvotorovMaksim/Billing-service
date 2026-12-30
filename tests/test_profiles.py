import secrets
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

from access_v4 import KeySet
from auth import authenticate
from settings import validate

ISSUER = "https://identity.test"


def test_reject_legacy_and_confused_tokens(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    verifier = KeySet(ISSUER)
    monkeypatch.setattr(verifier, "get", lambda kid: key.public_key())
    now = int(time.time())
    basic = dict(sub="2", iss=ISSUER, aud="billing", exp=now + 120, iat=now)
    claims = dict(basic, token_kind="user", client_id="e-commerce",
                  scope="billing:orders:create", products=[1], jti="example")
    headers = {"typ": "at+jwt", "kid": "one"}

    def read(raw):
        return verifier.read("Bearer " + raw, "billing")

    def sign(payload):
        return jwt.encode(payload, key, algorithm="RS256", headers=headers)

    assert read(sign(claims))["products"] == [1]
    invalid = [
        jwt.encode(basic, key, algorithm="RS256"),
        jwt.encode(claims, secrets.token_bytes(32), algorithm="HS256", headers=headers),
        sign(basic), sign(dict(claims, role="admin")),
        sign(dict(claims, aud=["billing"])), sign(dict(claims, aud="other")),
        sign(dict(claims, scope="")), sign(dict(claims, scope=["billing:orders:create"])),
    ]
    for field in ("scope", "aud", "token_kind", "client_id"):
        invalid.append(sign({k: v for k, v in claims.items() if k != field}))
    for token in invalid:
        with pytest.raises(HTTPException) as error:
            read(token)
        assert error.value.status_code == 401


def test_production_jwks_only(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("JWT_ISSUER", ISSUER)
    monkeypatch.delenv("AUTH_PROFILE", raising=False)
    validate()
    monkeypatch.setenv("AUTH_PROFILE", "v4")
    validate()
    for setting, value in [
        ("JWT_AUDIENCE", "other"), ("JWT_ISSUER", "http://identity.test"),
        ("JWT_ISSUER", ""), ("AUTH_PROFILE", "unknown"), ("AUTH_PROFILE", "pinned"),
        ("JWT_PUBLIC_KEY", "static"), ("ALGORITHM", "HS256"), ("JWT_SECRET_KEY", "unused")
    ]:
        with monkeypatch.context() as m:
            m.setenv(setting, value)
            with pytest.raises(RuntimeError):
                validate()
    monkeypatch.setenv("AUTH_PROFILE", "pinned")
    with pytest.raises(HTTPException) as error:
        authenticate("Bearer rejected")
    assert error.value.status_code == 503


def test_no_fallback_when_jwks_unavailable(monkeypatch):
    def offline():
        raise OSError()

    verifier = KeySet(ISSUER)
    monkeypatch.setattr(verifier, "fetch", offline)
    with pytest.raises(HTTPException) as error:
        verifier.get("one")
    assert error.value.status_code == 503
