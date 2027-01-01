import json
import intake
from uuid import UUID
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import PlainTextResponse, JSONResponse
from auth import authenticate, check_key
from db_provider import engine, one
from models import Actor, require
from schemas import Statement, Checkout, PaymentRequest, Order, Refund
from providers import registry
import ledger, refunds

router = APIRouter()


def key(idempotency_key: str = Header(default="")):
    return check_key(idempotency_key)


def view(p):
    state = p["state"]
    if state == "SUCCEEDED":
        action = "paid"
    elif state in ("FAILED", "CANCELLED"):
        action = "retry_order"
    elif state == "LEGACY" or p["next_check"] is None:
        action = "contact_support"
    elif state == "PENDING" and p["redirect_url"]:
        action = "continue_payment"
    elif state == "PENDING":
        action = "await_bank_closure"
    elif state == "AUTHORIZED":
        action = "await_capture"
    else:
        action = "reconciling"
    return {
        "next_action": action,
        "redirect_url": p["redirect_url"] if action == "continue_payment" else None,
        **{
            k: p[k]
            for k in (
                "id",
                "order_id",
                "provider",
                "provider_payment_id",
                "state",
                "amount_minor",
                "currency",
            )
        },
    }


@router.post("/api/v2/orders")
async def new(data: Order, actor: Actor = Depends(authenticate), k: str = Depends(key)):
    async with engine.begin() as c:
        order = await ledger.order_in(c, actor.id, k, data.model_dump())
        actor.product(order["product_id"])
        return order


@router.post("/api/v2/orders/{id}/payments")
async def start(id: UUID, actor: Actor = Depends(authenticate), k: str = Depends(key)):
    async with engine.begin() as c:
        await authorize_order(c, actor, id)
        p, b = await ledger.attempt(c, actor.id, k, id, registry)
    return view(await ledger.initiate(p, b))


@router.get("/api/v2/payments/{id}")
async def status(id: int, actor: Actor = Depends(authenticate)):
    async with engine.connect() as c:
        p = await one(c, "select * from payments where id=:id", id=id)
        require(p, 404)
        await authorize_order(c, actor, p["order_id"])
    actor.owns(p["user_id"])
    return view(p)


@router.post("/api/v2/payments/{id}/refunds")
async def refund(
    id: int, data: Refund, actor: Actor = Depends(authenticate), k: str = Depends(key)
):
    await admin_product(actor, id)
    r = await refunds.reserve(actor, k, id, data.model_dump(), registry, step_up=True)
    return {k: r[k] for k in ("id", "payment_id", "amount_minor", "status")}


async def legacy(data, actor, k, scope):
    require(data.user_id == actor.id, 403)
    body = data.model_dump()
    if "amount" in body:
        body["amount"] = format(body["amount"], ".2f")
    async with engine.begin() as c:
        o = await ledger.order_in(c, actor.id, k, body, scope)
        actor.product(o["product_id"])
        p, b = await ledger.attempt(
            c, actor.id, k, o["id"], registry, scope + "-attempt"
        )
    p = await ledger.initiate(p, b)
    result = view(p)
    if result["next_action"] not in ("continue_payment", "reconciling"):
        return result
    if result["next_action"] == "reconciling":
        result["order_id"] = str(result["order_id"])
        return JSONResponse(result, 202, headers={"Retry-After": "5"})
    if scope == "create":
        return dict(order_id=data.order_id, confirmation_url=p["redirect_url"])
    return dict(
        payment_id=p["provider_payment_id"],
        amount=p["amount_minor"] / 100,
        redirect_url=p["redirect_url"],
    )


@router.post("/create/")
async def create(data: PaymentRequest, actor: Actor = Depends(authenticate)):
    return await legacy(data, actor, check_key(data.order_id), "create")


@router.post("/payments")
async def checkout(
    data: Checkout, actor: Actor = Depends(authenticate), k: str = Depends(key)
):
    return await legacy(data, actor, k, "checkout")


def unique(items):
    d = dict(items)
    require(len(d) == len(items), 422)
    return d


async def hook(request, name):
    bank = registry(name)
    if name == "yookassa":
        intake.check_peer(request)
    require(
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        == "application/json",
        415,
    )
    raw = bytearray()
    async for part in request.stream():
        require(len(raw) + len(part) <= 65536, 413)
        raw.extend(part)
    try:
        data = json.loads(raw, object_pairs_hook=unique)
        require(isinstance(data, dict), 422)
        intake.complexity(data)
        event = bank.verify(data)
    except (KeyError, ValueError, TypeError, RecursionError):
        require(False, 422)
    await ledger.accept(name, bank.account, event)
    return PlainTextResponse("OK")


@router.post("/webhook")
@router.post("/webhooks/yookassa")
async def yoo(request: Request):
    return await hook(request, "yookassa")


@router.post("/webhooks/tbank")
async def tbank(request: Request):
    return await hook(request, "tbank")


@router.post("/api/v2/payments/{id}/refunds/reconcile")
async def reconcile_statement(
    id: int,
    data: Statement,
    actor: Actor = Depends(authenticate),
    k: str = Depends(key),
):
    await admin_product(actor, id)
    r = await refunds.attest(actor, k, id, data.model_dump(), step_up=True)
    return {key: r[key] for key in ("id", "payment_id", "amount_minor", "status")}


async def authorize_order(c, actor, oid):
    if actor.products is not None:
        o = await one(c, "select product_id,user_id from orders where id=:id", id=oid)
        require(o and actor.user_id == o["user_id"], 404)
        actor.product(o["product_id"])


async def admin_product(actor, pid):
    if actor.products is not None:
        async with engine.connect() as c:
            o = await one(
                c,
                "select product_id from orders join payments p on p.order_id=orders.id where p.id=:i",
                i=pid,
            )
            require(o, 404)
            actor.product(o["product_id"])
