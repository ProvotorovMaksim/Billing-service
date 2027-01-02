"""Domain boundary. PostgreSQL schema lives in immutable SQL migrations."""

from decimal import Decimal
from dataclasses import dataclass
import hashlib, json


def require(condition, status=409):
    if not condition:
        from fastapi import HTTPException

        raise HTTPException(status, "Request rejected")


def minor(value):
    d = Decimal(str(value))
    if (
        not d.is_finite()
        or not Decimal("0.01") <= d <= Decimal("99999999.99")
        or d.as_tuple().exponent < -2
    ):
        raise ValueError("Invalid RUB amount")
    return int(d * 100)


def rub(n):
    return format(Decimal(n) / 100, ".2f")


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Actor:
    id: int | None
    role: str
    actor_kind: str = ""
    client_id: str = ""
    scopes: frozenset = frozenset()
    products: frozenset | None = None
    grant_id: str | None = None
    jti: str | None = None
    grant_operation: str | None = None
    grant_resource: str | None = None
    grant_params_sha256: str | None = None
    grant_expires_at: object | None = None

    @property
    def user_id(self):
        return None if self.role == "service" else self.id

    @property
    def service_id(self):
        return (
            self.client_id
            if self.role == "service" or self.actor_kind == "delegated_user"
            else None
        )

    def product(self, p):
        require(self.products is None or p in self.products, 403)

    def owns(self, user):
        require((self.role == "user" and self.id == user) or self.role == "admin", 403)

    def admin(self):
        require(self.role == "admin", 403)


OPEN = ("INIT_PENDING", "UNKNOWN", "PENDING", "AUTHORIZED")


def transition(old, new):
    if old == new:
        return False
    if new == "SUCCEEDED":
        return old in (*OPEN, "FAILED", "CANCELLED")
    if old not in OPEN:
        return False
    if new in ("FAILED", "CANCELLED", "AUTHORIZED"):
        return True
    return new == "PENDING" and old in ("INIT_PENDING", "UNKNOWN")
