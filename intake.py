"""One trusted edge overwrites XFF. Uvicorn must not rewrite the peer."""

from ipaddress import ip_address, ip_network
from os import getenv
from db_provider import one, engine
from models import require

YOO = tuple(
    map(
        ip_network,
        (
            "185.71.76.0/27",
            "185.71.77.0/27",
            "77.75.153.0/25",
            "77.75.156.11",
            "77.75.156.35",
            "77.75.154.128/25",
            "2a02:5180::/32",
        ),
    )
)


def check_peer(request):
    try:
        peer = ip_address(request.client.host)
        proxies = [
            ip_address(x.strip())
            for x in getenv("TRUSTED_PROXIES", "").split(",")
            if x.strip()
        ]
        if peer in proxies:
            values = request.headers.getlist("x-forwarded-for")
            require(len(values) == 1, 403)
            peer = ip_address(values[0].strip())
        require(any(peer in net for net in YOO), 403)
    except (AttributeError, ValueError):
        require(False, 403)


def complexity(d):
    todo = [(d, 0)]
    count = 0
    while todo:
        item, depth = todo.pop()
        count += 1
        require(count <= 512 and depth <= 12, 422)
        if isinstance(item, (dict, list)):
            require(len(item) <= 128, 422)
            todo.extend(
                (v, depth + 1)
                for v in (item.values() if isinstance(item, dict) else item)
            )
        elif isinstance(item, str):
            require(len(item) <= 8192, 422)


async def take(scope, limit):
    async with engine.begin() as c:
        row = await one(
            c,
            """insert into budgets as b(scope,stamp,n) values(:scope,date_trunc('second',clock_timestamp()),1)
    on conflict(scope) do update set n=case when b.stamp<excluded.stamp then 1 else b.n+1 end,
    denied=b.denied+case when b.stamp>=excluded.stamp and b.n>=:lim then 1 else 0 end,
    stamp=greatest(b.stamp,excluded.stamp) returning n""",
            scope=scope,
            lim=limit,
        )
        return row["n"] <= limit
