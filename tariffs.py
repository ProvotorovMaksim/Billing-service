from fastapi import APIRouter, Depends, Header
from auth import authenticate
from auth import check_key
import admin_control
from db_provider import engine, one, run
from models import Actor, minor, require
from schemas import Tariff

router = APIRouter()


def key(idempotency_key: str = Header(default="")):
    return check_key(idempotency_key)
catalog = """select t.id,t.id tariff_id,t.name,t.product_id,t.amount_minor,t.amount_minor/100.0 price,t.currency,t.period_days,t.description,t.duration_months,t.features,t.max_devices,t.version from tariffs t join products p on p.id=t.product_id where p.active and t.active"""


@router.get("/tariffs")
@router.get("/tariffs/")
async def listing(product_id: int = 1):
    async with engine.connect() as c:
        return [
            dict(r)
            for r in (
                await run(
                    c,
                    catalog + " and t.product_id=:product order by t.id",
                    product=product_id,
                )
            ).mappings()
        ]


@router.get("/tariffs/{id}")
async def get(id: int):
    async with engine.connect() as c:
        row = await one(c, catalog + " and t.id=:id", id=id)
        require(row, 404)
        return row


@router.post("/tariffs/", status_code=201)
async def add(
    data: Tariff,
    actor: Actor = Depends(authenticate),
    idempotency_key: str = Depends(key),
):
    actor.admin()
    actor.product(data.product_id)
    async with engine.begin() as c:
        await admin_control.consume(
            c,
            actor,
            "tariffs:write",
            "tariff.create",
            str(data.product_id),
            idempotency_key,
            admin_control.tariff_params(data),
        )
        row = await one(
            c,
            """insert into tariffs(name,product_id,amount_minor,price,period_days,description,created_at,duration_months,features,max_devices)
    values(:name,:product_id,:n,:price,:period_days,:description,now(),:duration_months,:features,:max_devices) returning id""",
            **data.model_dump(),
            n=minor(data.price),
        )
        return await one(c, catalog + " and t.id=:id", **row)
