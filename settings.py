from os import getenv


def db_url():
    url = getenv("DATABASE_URL", "").replace(
        "postgresql://", "postgresql+asyncpg://", 1
    )
    if not url.startswith("postgresql+asyncpg://"):
        raise RuntimeError("Set DATABASE_URL (asyncpg)")
    return url


def brokers():
    a, b = getenv("KAFKA_BOOTSTRAP_SERVERS"), getenv("KAFKA_BROKER_URL")
    if a and b and a != b:
        raise RuntimeError("Conflicting Kafka aliases")
    return a or b


def secret(name):
    from pydantic import SecretStr

    value = SecretStr(getenv(name, ""))
    if not value.get_secret_value():
        raise RuntimeError("Missing " + name)
    return value


def validate_profile():
    # An omitted selector has only one meaning. No verifier fallback.
    if getenv("AUTH_PROFILE", "v4") != "v4":
        raise RuntimeError("Only AUTH_PROFILE=v4 is supported")
    if getenv("JWT_AUDIENCE", "billing") != "billing":
        raise RuntimeError("Expected JWT_AUDIENCE=billing")
    if any(getenv(k) for k in ("JWT_PUBLIC_KEY", "JWT_SECRET_KEY", "JWT_SECRET")):
        raise RuntimeError("Only JWKS verification is supported")
    for option in ("ALGORITHM", "JWT_ALGORITHM"):
        if getenv(option, "RS256") != "RS256":
            raise RuntimeError("Only RS256 is supported")


def validate_auth():
    from access_v4 import keys
    from fastapi import HTTPException

    validate_profile()
    secret("JWT_ISSUER")
    try:
        keys()  # Check the HTTPS origin and trust store without network I/O.
    except (HTTPException, OSError, ValueError):
        raise RuntimeError("Invalid JWKS issuer or trust store") from None


def validate():
    brokers()
    validate_profile()
    if getenv("APP_ENV") == "production":
        validate_auth()
    if getenv("APP_ENV", "development") not in ("production", "development", "test"):
        raise RuntimeError("Invalid environment")
    for name in ("YOOKASSA_ENABLED", "TBANK_ENABLED"):
        if getenv(name, "0") not in ("0", "1"):
            raise RuntimeError("Invalid flag")

    if getenv("BANK_MODE", "off") not in ("off", "sandbox", "live"):
        raise RuntimeError("Invalid mode")
    if getenv("LEGACY_TOPIC", "") not in ("", "payment", "payment_success"):
        raise RuntimeError("Invalid projection")
    if getenv("APP_ENV", "development") == "production":
        if getenv("BANK_MODE") == "sandbox":
            raise RuntimeError("Separate environments required")
    if getenv("BANK_MODE") == "live" and (
        getenv("APP_ENV") != "production" or getenv("ALLOW_LIVE") != "approved"
    ):
        raise RuntimeError("Live locked")
