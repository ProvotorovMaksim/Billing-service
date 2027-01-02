from fastapi import APIRouter, Depends
from auth import authenticate
from db_provider import engine, one, lock
from models import Actor, require
from schemas import Subscription

router = APIRouter()
VALID = "verified and status='ACTIVE' and start_date<=now() and end_date>now()"


async def plan(c, id):
    row = await one(
        c,
        """select t.*,p.provider from tariffs t join products p on p.id=t.product_id where t.id=:id and t.active and p.active for share""",
        id=id,
    )
    require(row, 404)
    return row


async def ensure_subscription(c, uid, t):
    args = dict(u=uid, p=t["product_id"], t=t["id"])
    await lock(c, f"sub:{uid}:{args['p']}")
    existing = await one(
        c,
        """select * from subscriptions where user_id=:u and product_id=:p and tariff_id=:t order by (status='ACTIVE') desc,id desc limit 1""",
        **args,
    )
    return existing or await one(
        c,
        """insert into subscriptions(user_id,product_id,tariff_id,status,start_date) values(:u,:p,:t,'PENDING',now()) returning *""",
        **args,
    )


@router.post("/subscriptions/", status_code=201)
async def add(data: Subscription, actor: Actor = Depends(authenticate)):
    actor.owns(data.user_id)
    async with engine.begin() as c:
        t = await plan(c, data.tariff_id)
        actor.product(t["product_id"])
        row = await ensure_subscription(c, data.user_id, t)
        return {**data.model_dump(), "id": row["id"]}


@router.get("/subscriptions/user/{user_id}")
async def current(
    user_id: int, product_id: int = 1, actor: Actor = Depends(authenticate)
):
    actor.product(product_id)
    if actor.role != "service":
        actor.owns(user_id)
    async with engine.connect() as c:
        row = await one(
            c,
            f"select * from subscriptions where user_id=:u and product_id=:p and {VALID}",
            u=user_id,
            p=product_id,
        )
        require(row, 404)
        actor.product(row["product_id"])
        return row


@router.get("/api/v2/entitlements/{product_id}/{user_id}")
async def entitlement(
    product_id: int, user_id: int, actor: Actor = Depends(authenticate)
):
    require(actor.role in ("service", "admin"), 403)
    async with engine.begin() as c:
        await lock(c, f"sub:{user_id}:{product_id}")
        actor.product(product_id)
        s = await one(
            c,
            f"select * from subscriptions where user_id=:u and product_id=:p and {VALID} for share",
            u=user_id,
            p=product_id,
        )
        require(s, 404)
        term = (
            await one(
                c,
                """select o.version,o.plan_max_devices,o.plan_features,o.plan_months,a.effective_end from applied_entitlements a join orders o on o.id=a.order_id where a.subscription_id=:id and a.revoked_at is null and a.effective_start<=now() and a.effective_end>now()""",
                id=s["id"],
            )
            or {}
        )

    return {
        "active": True,
        "aggregate_version": s["aggregate_version"],
        "limits_version": term.get("version"),
        "max_devices": term.get("plan_max_devices"),
        "features": term.get("plan_features"),
        "duration_months": term.get("plan_months"),
        "limits_until": term.get("effective_end"),
        "user_id": user_id,
        "product_id": product_id,
        "subscription_id": s["id"],
        "ends_at": s["end_date"],
    }


@router.get("/subscriptions/{id}")
async def get(id: int, actor: Actor = Depends(authenticate)):
    async with engine.connect() as c:
        s = await one(
            c, f"select *,({VALID}) entitled from subscriptions where id=:id", id=id
        )
        require(s, 404)
        actor.product(s["product_id"])
        actor.owns(s["user_id"])
        if s["status"] == "ACTIVE" and not s["entitled"]:
            s["status"] = "EXPIRED"
        return s


@router.get("/api/v2/subscriptions/{id}/snapshot")
async def snapshot(id: int, actor: Actor = Depends(authenticate)):
    require(actor.role in ("service", "admin"), 403)
    async with engine.connect() as c:
        row = await one(
            c,
            f"select id,aggregate_version,user_id,product_id,status,end_date,({VALID}) entitled from subscriptions where id=:id",
            id=id,
        )
        require(row, 404)
        actor.product(row["product_id"])
        return row
