from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator
from decimal import Decimal
from models import minor


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Tariff(Strict):
    name: str = Field(min_length=1, max_length=100)
    price: Decimal
    period_days: int = Field(strict=True, ge=1, le=3650)
    description: str = Field(max_length=1000)
    product_id: PositiveInt = 1
    duration_months: PositiveInt | None = None
    max_devices: PositiveInt | None = None
    features: str | None = Field(default=None, max_length=500)

    @field_validator("price")
    @classmethod
    def valid(cls, x):
        minor(x)
        return x


class Subscription(Strict):
    user_id: PositiveInt
    tariff_id: PositiveInt


class Order(Strict):
    tariff_id: PositiveInt
    promo_code: str | None = Field(default=None, max_length=0)


class Checkout(Order):
    user_id: PositiveInt


class PaymentRequest(Strict):
    amount: Decimal
    user_id: PositiveInt
    order_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,100}$")
    subscription_id: PositiveInt

    @field_validator("amount")
    @classmethod
    def valid(cls, x):
        minor(x)
        return x


class Refund(Strict):
    amount_minor: int = Field(strict=True, gt=0, le=9999999999)
    reason: str = Field(pattern=r"^[a-z_]{2,40}$")


from uuid import UUID
from typing import Literal


class Statement(Refund):
    refund_id: UUID | None
    operation: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    payment_ref: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    outcome: Literal["SUCCEEDED", "FAILED"]
    confirmed: bool = Field(strict=True)
