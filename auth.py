from os import getenv
import jwt
from fastapi import Header, HTTPException
from models import Actor, require


def authenticate(authorization: str = Header(default="")) -> Actor:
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
