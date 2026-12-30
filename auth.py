from os import getenv
import jwt
from access_v4 import keys
from fastapi import Request, Header, HTTPException
from models import Actor, require


def authenticate(
    authorization: str = Header(default=""), request: Request = None
) -> Actor:
    if getenv("AUTH_PROFILE") == "v4":
        require(
            request
            and request.url.scheme == "https"
            and len(request.headers.getlist("authorization")) == 1,
            401,
        )
        return resource_actor(
            keys().read(authorization, "billing"),
            request.method,
            request.scope["route"].path,
        )
    require(getenv("AUTH_PROFILE", "pinned") == "pinned", 503)
    key = getenv("JWT_PUBLIC_KEY", "").replace("\\n", "\n")
    issuer, aud = getenv("JWT_ISSUER"), getenv("JWT_AUDIENCE")
    require(authorization.startswith("Bearer ") and len(authorization) < 8192, 401)
    require(key and issuer and aud, 503)
    try:
        claims = jwt.decode(
            authorization[7:],
            key,
            algorithms=["RS256"],
            issuer=issuer,
            audience=aud,
            options={"require": ["exp", "sub", "aud", "iss"]},
        )
        uid = int(claims["sub"])
        require(0 < uid <= 2147483647 and str(uid) == claims["sub"], 401)
        role = claims.get("role", "user")
        require(role in ("user", "service", "admin"), 403)
        return Actor(uid, role)
    except (jwt.PyJWTError, ValueError, TypeError):
        raise HTTPException(401, "Invalid bearer") from None


def check_key(value):
    require(
        value
        and 1 <= len(value) <= 128
        and value.isascii()
        and value.isprintable()
        and not any(ch.isspace() for ch in value),
        422,
    )
    return value


# Complete method and FastAPI path template. No prefix exceptions.
RULES = {
    ("POST", "/api/v2/orders"): ("orders:create", "owner"),
    ("POST", "/api/v2/orders/{id}/payments"): ("payments:create", "owner"),
    ("GET", "/api/v2/payments/{id}"): ("payments:read", "owner"),
    ("POST", "/create/"): ("payments:create", "legacy"),
    ("POST", "/payments"): ("payments:create", "legacy"),
    ("POST", "/subscriptions/"): ("orders:create", "owner"),
    ("GET", "/subscriptions/user/{user_id}"): ("subscriptions:read", "owner"),
    ("GET", "/subscriptions/{id}"): ("subscriptions:read", "owner"),
    ("GET", "/api/v2/entitlements/{product_id}/{user_id}"): (
        "entitlements:read",
        "service",
    ),
    ("GET", "/api/v2/subscriptions/{id}/snapshot"): ("snapshots:read", "service"),
    ("GET", "/internal/metrics"): ("metrics:read", "service"),
    ("POST", "/tariffs/"): ("tariffs:write", "admin"),
    ("POST", "/api/v2/payments/{id}/refunds"): ("refunds:create", "admin"),
    ("POST", "/api/v2/payments/{id}/refunds/reconcile"): ("refunds:reconcile", "admin"),
}


def resource_actor(a, method, path):
    rule = RULES.get((method, path))
    require(rule, 403)
    scope, kind = rule
    scopes = frozenset(a["scope"].split())
    require("billing:" + scope in scopes, 403)
    subject = a["token_kind"]
    client = a["client_id"]
    uid = None if subject == "service" else int(a["sub"])
    if kind in ("owner", "legacy"):
        require(subject in ("user", "delegated_user") and client == "e-commerce", 403)
        require(kind != "legacy" or "billing:orders:create" in scopes, 403)
    elif kind == "service":
        allowed = {
            "metrics:read": {"monitoring"},
            "entitlements:read": {"provisioning", "e-commerce"},
            "snapshots:read": {"provisioning"},
        }
        require(subject == "service" and client in allowed[scope], 403)
    else:
        require(
            subject == "admin"
            and client == "operations"
            and getenv("APP_ENV") == "test"
            and getenv("BANK_MODE") == "off",
            403,
        )
    return Actor(
        uid,
        "user" if subject == "delegated_user" else subject,
        subject,
        client,
        scopes,
        frozenset(a.get("products", [])),
    )
