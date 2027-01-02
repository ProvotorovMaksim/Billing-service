"""Only operator-selected HTTPS endpoints. No caller-supplied URLs."""

import hashlib, hmac, os, re
from typing import Protocol, TypedDict, NotRequired
from dataclasses import dataclass
from urllib.parse import urlsplit
from models import require, rub, minor
from settings import secret


class Payment(TypedDict):
    provider_payment_id: str | None
    merchant_order_ref: str
    amount_minor: int
    provider_idempotency_key: object


class Hook(TypedDict):
    ref: NotRequired[str]
    amount: NotRequired[int]
    external: str
    kind: str
    event: str


@dataclass(frozen=True)
class Created:
    external: str
    url: str


@dataclass(frozen=True)
class Fact:
    external: str
    account: str
    ref: str
    amount: int
    currency: str
    state: str
    raw: str
    url: str | None = None


@dataclass(frozen=True)
class Return:
    external: str
    payment: str
    amount: int
    state: str
    local: str | None = None


class PaymentProvider(Protocol):
    account: str

    async def create_payment(self, p: Payment) -> Created: ...
    async def get_payment(self, id: str) -> Fact: ...
    async def reconcile_order(self, p: Payment) -> Fact: ...
    def verify(self, data: dict) -> Hook: ...
    async def cancel(self, p: Payment, key: str) -> Fact: ...
    async def refund(self, p: Payment, r: dict) -> Return: ...
    async def get_refund(self, id: str) -> Return: ...


class Review(Exception):
    pass


class Temporary(Exception):
    pass


class Rejected(Exception):
    pass


def identifier(x):
    require(type(x) in (str, int) and re.fullmatch("[a-zA-Z0-9_-]{1,100}", str(x)), 422)
    return str(x)


def positive(x):
    require(type(x) is int and x > 0, 422)
    return x


def https(url, hosts):
    u = urlsplit(url)
    require(
        u.scheme == "https"
        and u.netloc in hosts
        and "\\" not in url
        and not any(ord(ch) <= 32 for ch in url),
        502,
    )
    return url


class Client:
    def __init__(self, http, account, password, test=True):
        self.http = http
        self.account = identifier(account)
        self.password = password
        self.test = test

    async def request(self, method, path, **options):
        import httpx

        if getattr(self, "limited", False):
            from intake import take

            lane = (
                "read"
                if method == "GET" or path in ("GetState", "CheckOrder")
                else "write"
            )
            if not await take(
                "bank." + type(self).__name__ + "." + lane, 24 if lane == "read" else 12
            ):
                raise Temporary()
        try:
            r = await self.http.request(method, self.base + path, **options)
        except httpx.TransportError:
            raise Temporary() from None
        if r.status_code >= 500 or r.status_code in (408, 429):
            raise Temporary()
        if not r.is_success:
            raise Rejected()
        return r.json()


class Yoo(Client):
    base = "https://api.yookassa.ru/v3/"

    async def call(self, path, key=None, **data):
        return await self.request(
            "POST" if key else "GET",
            path,
            auth=(self.account, self.password.get_secret_value()),
            headers={"Idempotence-Key": str(key)} if key else {},
            json=data or None,
        )

    def verify(self, d):
        event = d["event"]
        require(
            d["type"] == "notification"
            and event
            in (
                "payment.succeeded",
                "payment.waiting_for_capture",
                "payment.canceled",
                "refund.succeeded",
            ),
            422,
        )
        return Hook(
            external=identifier(d["object"]["id"]),
            kind=event.split(".")[0],
            event=event,
        )

    @staticmethod
    def resume_url(d):
        from fastapi import HTTPException

        confirmation = d.get("confirmation") or {}
        if isinstance(confirmation, dict) and confirmation.get("type") == "redirect":
            try:
                return https(
                    confirmation.get("confirmation_url", ""),
                    {"yookassa.ru", "yoomoney.ru"},
                )
            except (ValueError, TypeError, HTTPException):
                return None
        return None

    def normalize(self, d):
        require(
            d["test"] is self.test and d["recipient"]["account_id"] == self.account, 422
        )
        raw = d["status"]
        states = {
            "pending": "PENDING",
            "waiting_for_capture": "AUTHORIZED",
            "succeeded": "SUCCEEDED",
            "canceled": "CANCELLED",
        }
        require(raw in states and (raw != "succeeded" or d["paid"] is True), 422)
        return Fact(
            identifier(d["id"]),
            self.account,
            d["metadata"]["attempt"],
            minor(d["amount"]["value"]),
            d["amount"]["currency"],
            states[raw],
            raw,
            self.resume_url(d) if raw == "pending" else None,
        )

    async def create_payment(self, p):
        d = await self.call(
            "payments",
            p["provider_idempotency_key"],
            amount=dict(value=rub(p["amount_minor"]), currency="RUB"),
            capture=True,
            metadata=dict(attempt=p["merchant_order_ref"]),
            confirmation=dict(type="redirect", return_url=os.environ["RETURN_URL"]),
        )
        fact = self.normalize(d)
        require(
            fact.ref == p["merchant_order_ref"]
            and fact.amount == p["amount_minor"]
            and fact.currency == "RUB",
            502,
        )
        return Created(
            fact.external,
            https(
                d["confirmation"]["confirmation_url"], {"yookassa.ru", "yoomoney.ru"}
            ),
        )

    async def get_payment(self, id):
        return self.normalize(await self.call("payments/" + identifier(id)))

    async def reconcile_order(self, p):
        # Bounded scan. Misses stay unknown, never re-create.
        start = p["created_at"].isoformat()
        result = await self.request(
            "GET",
            "payments",
            params={"created_at.gte": start, "limit": 100},
            auth=(self.account, self.password.get_secret_value()),
        )
        matches = [
            x
            for x in result["items"]
            if (x.get("metadata") or {}).get("attempt") == p["merchant_order_ref"]
        ]
        if len(matches) != 1 or result.get("next_cursor"):
            raise Review()
        return await self.get_payment(matches[0]["id"])

    async def cancel(self, p, key):
        return self.normalize(
            await self.call(
                "payments/" + identifier(p["provider_payment_id"]) + "/cancel", key
            )
        )

    def returned(self, d):
        require(d["amount"]["currency"] == "RUB", 422)
        return Return(
            identifier(d["id"]),
            identifier(d["payment_id"]),
            minor(d["amount"]["value"]),
            {"succeeded": "SUCCEEDED", "pending": "PENDING", "canceled": "FAILED"}[
                d["status"]
            ],
            (d.get("metadata") or {}).get("billing_refund"),
        )

    async def refund(self, p, r):
        return self.returned(
            await self.call(
                "refunds",
                r["id"],
                metadata={"billing_refund": str(r["id"])},
                payment_id=p["provider_payment_id"],
                amount=dict(value=rub(r["amount_minor"]), currency="RUB"),
            )
        )

    async def recover_refund(self, p, r):
        data = await self.request(
            "GET",
            "refunds",
            params={"created_at.gte": r["created_at"].isoformat(), "limit": 100},
            auth=(self.account, self.password.get_secret_value()),
        )
        matches = [
            item
            for item in data["items"]
            if (item.get("metadata") or {}).get("billing_refund") == str(r["id"])
            and item["payment_id"] == p["provider_payment_id"]
        ]
        if len(matches) != 1 or data.get("next_cursor"):
            raise Review()
        ref = identifier(matches[0]["id"])
        fact = await self.get_refund(ref)
        if fact.external != ref or fact.local != str(r["id"]):
            raise Review()
        return fact

    async def get_refund(self, id):
        return self.returned(await self.call("refunds/" + identifier(id)))


def token(d, password):
    require("Password" not in d, 422)
    values = {"Password": password}
    for k, v in d.items():
        if k == "Token" or isinstance(v, (dict, list)):
            continue
        require(type(v) in (bool, int, str), 422)
        values[k] = str(v).lower() if isinstance(v, bool) else str(v)
    return hashlib.sha256(
        "".join(values[k] for k in sorted(values)).encode("utf-8")
    ).hexdigest()


class TBank(Client):
    base = "https://securepay.tinkoff.ru/v2/"

    def verify(self, d):
        signature = d["Token"]
        require(
            isinstance(signature, str)
            and signature.isascii()
            and hmac.compare_digest(
                token(d, self.password.get_secret_value()), signature
            )
            and d["TerminalKey"] == self.account,
            403,
        )
        positive(d["Amount"])
        identifier(d["OrderId"])
        return Hook(
            external=identifier(d["PaymentId"]),
            kind="payment",
            event=identifier(d["Status"]),
            ref=identifier(d["OrderId"]),
            amount=positive(d["Amount"]),
        )

    async def call(self, path, **kw):
        d = dict(TerminalKey=self.account, **kw)
        d["Token"] = token(d, self.password.get_secret_value())
        bearer = secret("TBANK_BEARER").get_secret_value()
        result = await self.request(
            "POST", path, json=d, headers={"Authorization": "Bearer " + bearer}
        )
        if result.get("Success") is not True or str(result.get("ErrorCode")) != "0":
            raise Rejected()
        require(result["TerminalKey"] == self.account, 502)
        return result

    async def create_payment(self, p):
        d = await self.call(
            "Init",
            OrderId=p["merchant_order_ref"],
            Amount=p["amount_minor"],
            PayType="O",
        )
        require(
            d["OrderId"] == p["merchant_order_ref"]
            and positive(d["Amount"]) == p["amount_minor"],
            502,
        )
        return Created(
            identifier(d["PaymentId"]),
            https(d["PaymentURL"], {"securepay.tinkoff.ru", "securepay.tbank.ru"}),
        )

    async def get_payment(self, id):
        d = await self.call("GetState", PaymentId=identifier(id))
        require(
            identifier(d["PaymentId"]) == id
            and d.get("Currency", "643") in ("643", 643, "RUB"),
            502,
        )
        states = {
            "NEW": "PENDING",
            "FORM_SHOWED": "PENDING",
            "AUTHORIZED": "AUTHORIZED",
            "CONFIRMED": "SUCCEEDED",
            "REJECTED": "FAILED",
            "CANCELED": "CANCELLED",
            "DEADLINE_EXPIRED": "CANCELLED",
            "REVERSED": "CANCELLED",
        }
        raw = d["Status"]
        if raw not in states:
            raise Review()
        return Fact(
            id,
            self.account,
            d["OrderId"],
            positive(d["Amount"]),
            "RUB",
            states[raw],
            raw,
        )

    async def reconcile_order(self, p):
        d = await self.call("CheckOrder", OrderId=p["merchant_order_ref"])
        if len(d["Payments"]) != 1:
            raise Review()
        return await self.get_payment(identifier(d["Payments"][0]["PaymentId"]))

    async def cancel(self, p, key):
        await self.call(
            "Cancel",
            PaymentId=identifier(p["provider_payment_id"]),
            ExternalRequestId=str(key),
        )
        return await self.get_payment(p["provider_payment_id"])

    async def refund(self, p, r):
        d = await self.call(
            "Cancel",
            PaymentId=identifier(p["provider_payment_id"]),
            Amount=r["amount_minor"],
            ExternalRequestId=str(r["id"]),
        )
        require(
            identifier(d["PaymentId"]) == p["provider_payment_id"]
            and d["OriginalAmount"] == p["amount_minor"] - p["returned"]
            and d["NewAmount"] == d["OriginalAmount"] - r["amount_minor"]
            and d["Status"] == ("PARTIAL_REFUNDED" if d["NewAmount"] else "REFUNDED"),
            502,
        )
        return Return(
            str(r["id"]), p["provider_payment_id"], r["amount_minor"], "SUCCEEDED"
        )

    async def recover_refund(self, p, r):
        # GetState is payment-level evidence only, never proof of this Cancel.
        d = await self.call("GetState", PaymentId=identifier(p["provider_payment_id"]))
        require(
            identifier(d["PaymentId"]) == p["provider_payment_id"]
            and d["OrderId"] == p["merchant_order_ref"],
            422,
        )
        raise Review(identifier(d["Status"]))

    async def get_refund(self, id):
        raise Review()


class Synthetic:
    """Deterministic in-memory provider used only by disposable test stands.

    It has no network client, credentials, or production configuration path.
    ``configure`` refuses to register it unless APP_ENV=test and the explicit
    SYNTHETIC_PROVIDER_ENABLED=1 flag are both present.
    """

    account = "synthetic-test"

    def __init__(self):
        self.payments = {}
        self.by_key = {}
        self.refunds = {}
        self.refunds_by_key = {}

    @staticmethod
    def _external(prefix, value):
        return prefix + "-" + hashlib.sha256(str(value).encode()).hexdigest()[:24]

    def _failure(self, operation):
        outcome = os.getenv("SYNTHETIC_" + operation.upper() + "_OUTCOME", "success")
        if outcome == "timeout":
            raise Temporary()
        if outcome == "reject":
            raise Rejected()

    async def create_payment(self, p):
        self._failure("init")
        key = str(p["provider_idempotency_key"])
        if key in self.by_key:
            return self.by_key[key]
        external = self._external("pay", key)
        fact = Fact(external, self.account, p["merchant_order_ref"], p["amount_minor"], "RUB", "SUCCEEDED", "synthetic_succeeded", "https://synthetic.invalid/pay/" + external)
        self.payments[external] = fact
        result = Created(external, fact.url)
        self.by_key[key] = result
        return result

    async def get_payment(self, id):
        self._failure("get")
        require(id in self.payments, 404)
        return self.payments[id]

    async def reconcile_order(self, p):
        matches = [x for x in self.payments.values() if x.ref == p["merchant_order_ref"]]
        require(len(matches) == 1, 502)
        return matches[0]

    def verify(self, data):
        require(data.get("provider") == "synthetic" and data.get("event") in {"payment.succeeded", "payment.canceled", "refund.succeeded"}, 422)
        return Hook(external=identifier(data["external"]), kind="refund" if data["event"] == "refund.succeeded" else "payment", event=data["event"], ref=data.get("ref"), amount=data.get("amount"))

    async def cancel(self, p, key):
        self._failure("cancel")
        fact = await self.get_payment(p["provider_payment_id"])
        cancelled = Fact(fact.external, fact.account, fact.ref, fact.amount, fact.currency, "CANCELLED", "synthetic_cancelled", fact.url)
        self.payments[fact.external] = cancelled
        return cancelled

    async def refund(self, p, r):
        self._failure("refund")
        key = str(r["id"])
        if key in self.refunds_by_key:
            return self.refunds_by_key[key]
        fact = await self.get_payment(p["provider_payment_id"])
        returned = sum(x.amount for x in self.refunds.values() if x.payment == fact.external)
        require(returned + r["amount_minor"] <= fact.amount, 422)
        result = Return(self._external("refund", key), fact.external, r["amount_minor"], "SUCCEEDED", key)
        self.refunds[result.external] = result
        self.refunds_by_key[key] = result
        return result

    async def get_refund(self, id):
        self._failure("refund_read")
        require(id in self.refunds, 404)
        return self.refunds[id]


banks: dict[str, PaymentProvider] = {}


def registry(name):
    require(name in banks, 503)
    return banks[name]


def configure():
    import settings

    settings.validate()
    mode = os.getenv("BANK_MODE", "off")
    if mode == "off" and os.getenv("SYNTHETIC_PROVIDER_ENABLED") != "1":
        return None
    if os.getenv("SYNTHETIC_PROVIDER_ENABLED") == "1":
        require(os.getenv("APP_ENV") == "test" and mode == "off", 503)
        banks.clear()
        banks["synthetic"] = Synthetic()
        return None
    import httpx

    http = httpx.AsyncClient(
        timeout=httpx.Timeout(8, connect=3),
        limits=httpx.Limits(max_connections=12),
        trust_env=False,
        follow_redirects=False,
    )
    for name, cls in [("yookassa", Yoo), ("tbank", TBank)]:
        prefix = name.upper()
        if os.getenv(prefix + "_ENABLED") != "1":
            continue
        account = secret(prefix + "_ACCOUNT").get_secret_value()
        if name == "tbank":
            secret("TBANK_BEARER")
            require(
                account.endswith("DEMO") == (mode == "sandbox")
                and os.getenv("TBANK_CURRENCY") == "RUB",
                503,
            )
        else:
            key = secret("YOOKASSA_PASSWORD").get_secret_value()
            require(key.startswith("test_" if mode == "sandbox" else "live_"), 503)
            https(os.environ["RETURN_URL"], {os.environ["RETURN_HOST"]})
        banks[name] = cls(
            http, account, secret(prefix + "_PASSWORD"), mode == "sandbox"
        )
        banks[name].limited = True
    return http


async def close(http):
    banks.clear()
    if http:
        await http.aclose()
