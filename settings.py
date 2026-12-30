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


def validate():
    brokers()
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
        for name in ("JWT_PUBLIC_KEY", "JWT_AUDIENCE", "JWT_ISSUER"):
            secret(name)
        if getenv("BANK_MODE") == "sandbox":
            raise RuntimeError("Separate environments required")
    if getenv("BANK_MODE") == "live" and (
        getenv("APP_ENV") != "production" or getenv("ALLOW_LIVE") != "approved"
    ):
        raise RuntimeError("Live locked")
