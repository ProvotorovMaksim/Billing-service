"""Owner-controlled step-up grants and append-only administration audit."""

from datetime import datetime, timezone
from uuid import UUID

from db_provider import one, run
from models import require

CAPABILITIES = {"refunds:create", "refunds:reconcile", "tariffs:write"}


def _capability(value):
    require(value in CAPABILITIES, 422)
    return value


async def issue(
    c,
    *,
    grant_id: str,
    operator_id: int,
    token_jti: str,
    capability: str,
    expires_at: datetime,
    approval_ref: str,
    created_by: int,
    max_uses: int = 1,
    operation: str = "",
    resource: str = "",
    params_sha256: str = "",
):
    """Insert a grant from an owner-approved procedure.

    This function is intentionally not exposed as an HTTP route.  The caller
    must run it from a protected operator workflow with a separate approval;
    token minting remains the identity service's responsibility.
    """

    _capability(capability)
    require(max_uses == 1, 422)
    require(operator_id > 0 and created_by > 0 and token_jti and approval_ref, 422)
    require(expires_at.tzinfo is not None, 422)
    require(expires_at > datetime.now(timezone.utc), 422)
    UUID(grant_id)
    await run(
        c,
        """insert into admin_grants
           (grant_id,operator_id,token_jti,capability,expires_at,approval_ref,created_by,max_uses,operation,resource,params_sha256)
           values(:grant_id,:operator_id,:token_jti,:capability,:expires_at,:approval_ref,:created_by,:max_uses,:operation,:resource,:params_sha256)""",
        grant_id=grant_id,
        operator_id=operator_id,
        token_jti=token_jti,
        capability=capability,
        expires_at=expires_at,
        approval_ref=approval_ref,
        created_by=created_by,
        max_uses=max_uses,
        operation=operation,
        resource=resource,
        params_sha256=params_sha256,
    )


async def revoke(c, grant_id: str, revoked_by: int, reason: str):
    UUID(grant_id)
    require(revoked_by > 0 and reason and len(reason) <= 256, 422)
    row = await one(
        c,
        """update admin_grants set revoked_at=now()
           where grant_id=:grant_id and revoked_at is null returning *""",
        grant_id=grant_id,
    )
    require(row, 404)
    await audit(
        c,
        grant_id=grant_id,
        operator_id=revoked_by,
        token_jti=row["token_jti"],
        capability=row["capability"],
        operation="grant.revoke",
        resource=grant_id,
        idempotency_key=None,
        outcome="REVOKED",
        reason=reason,
    )


async def consume(c, actor, capability: str, operation: str, resource: str, key: str, params_sha256: str = ""):
    """Atomically consume one grant and write an authorization audit record."""

    _capability(capability)
    require(actor.role == "admin" and actor.grant_id and actor.jti, 403)
    row = await one(
        c,
        """select * from admin_grants where grant_id=:grant_id for update""",
        grant_id=actor.grant_id,
    )
    if not row and actor.grant_operation == operation and actor.grant_resource == resource and actor.grant_params_sha256 == (params_sha256 or actor.grant_params_sha256):
        await run(c, """insert into admin_grants(grant_id,operator_id,token_jti,capability,expires_at,approval_ref,created_by,max_uses,operation,resource,params_sha256)
                       values(:id,:operator,:jti,:capability,:expires,:approval,:operator,1,:operation,:resource,:params)""",
                 id=actor.grant_id, operator=actor.id, jti=actor.jti, capability=capability,
                 expires=actor.grant_expires_at, approval="auth-issued", operation=operation,
                 resource=resource, params=params_sha256 or actor.grant_params_sha256)
        row = await one(c, "select * from admin_grants where grant_id=:grant_id for update", grant_id=actor.grant_id)
    require(
        row
        and row["operator_id"] == actor.id
        and row["token_jti"] == actor.jti
        and row["capability"] == capability
        and row["revoked_at"] is None
        and row["expires_at"] > datetime.now(timezone.utc)
        and row["uses"] < row["max_uses"],
        403,
    )
    require(not row["operation"] or row["operation"] == operation, 403)
    require(not row["resource"] or row["resource"] == resource, 403)
    require(not row["params_sha256"] or row["params_sha256"] == (params_sha256 or actor.grant_params_sha256), 403)
    await run(
        c,
        "update admin_grants set uses=uses+1 where grant_id=:grant_id",
        grant_id=actor.grant_id,
    )
    await audit(
        c,
        grant_id=actor.grant_id,
        operator_id=actor.id,
        token_jti=actor.jti,
        capability=capability,
        operation=operation,
        resource=resource,
        idempotency_key=key,
        outcome="AUTHORIZED",
        reason="step_up_mfa",
    )


async def audit(
    c,
    *,
    grant_id,
    operator_id,
    token_jti,
    capability,
    operation,
    resource,
    idempotency_key,
    outcome,
    reason,
):
    await run(
        c,
        """insert into admin_audit
           (grant_id,operator_id,token_jti,capability,operation,resource,idempotency_key,outcome,reason)
           values(:grant_id,:operator_id,:token_jti,:capability,:operation,:resource,:idempotency_key,:outcome,:reason)""",
        grant_id=grant_id,
        operator_id=operator_id,
        token_jti=token_jti,
        capability=capability,
        operation=operation,
        resource=str(resource),
        idempotency_key=idempotency_key,
        outcome=outcome,
        reason=reason,
    )
