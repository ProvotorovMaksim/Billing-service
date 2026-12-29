"""Domain boundary. PostgreSQL schema lives in immutable SQL migrations."""

from decimal import Decimal
from dataclasses import dataclass
from datetime import datetime
import hashlib, json
from fastapi import HTTPException


def require(condition, status=409):
    if not condition:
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
    id: int
    role: str

    def owns(self, user):
        require(self.id == user or self.role == "admin", 403)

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
