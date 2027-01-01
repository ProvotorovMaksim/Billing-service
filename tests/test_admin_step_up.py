from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

import admin_control
from db_provider import engine, one, run
from models import Actor

PARAMS = admin_control.refund_params("p1", 100, "RUB", "test")


def actor(grant_id, jti="jti-step-up"):
    return Actor(
        7,
        "admin",
        "admin",
        "operations",
        frozenset({"billing:refunds:create"}),
        frozenset({1}),
        str(grant_id),
        jti,
        "refund.create",
        "p1",
        PARAMS,
        datetime.now(timezone.utc) + timedelta(minutes=2),
    )


async def make_grant(capability="refunds:create", expires=None):
    grant_id = uuid4()
    async with engine.begin() as c:
        await admin_control.issue(
            c,
            grant_id=str(grant_id),
            operator_id=7,
            token_jti="jti-step-up" + str(grant_id),
            capability=capability,
            expires_at=expires or datetime.now(timezone.utc) + timedelta(minutes=2),
            approval_ref="ticket-test-1",
            created_by=99,
            operation="refund.create",
            resource="p1",
            params_sha256=PARAMS,
        )
    return grant_id


async def test_step_up_is_one_use_and_audited(database):
    grant_id = await make_grant()
    a = actor(grant_id, "jti-step-up" + str(grant_id))
    async with engine.begin() as c:
        await admin_control.consume(c, a, "refunds:create", "refund.create", "p1", "k1", PARAMS)
    with pytest.raises(HTTPException) as exc:
        async with engine.begin() as c:
            await admin_control.consume(c, a, "refunds:create", "refund.create", "p1", "k2", PARAMS)
    assert exc.value.status_code == 403
    async with engine.connect() as c:
        assert await one(c, "select uses from admin_grants where grant_id=:id", id=str(grant_id)) == {"uses": 1}
        assert await one(c, "select outcome from admin_audit where grant_id=:id", id=str(grant_id)) == {"outcome": "AUTHORIZED"}


async def test_revoke_blocks_grant_and_audit_is_append_only(database):
    grant_id = await make_grant()
    a = actor(grant_id, "jti-step-up" + str(grant_id))
    async with engine.begin() as c:
        await admin_control.revoke(c, str(grant_id), 99, "owner_cancelled")
    with pytest.raises(HTTPException) as exc:
        async with engine.begin() as c:
            await admin_control.consume(c, a, "refunds:create", "refund.create", "p1", "k1", PARAMS)
    assert exc.value.status_code == 403
    async with engine.connect() as c:
        assert await one(c, "select count(*) n from admin_audit where grant_id=:id", id=str(grant_id)) == {"n": 1}


async def test_parallel_consumers_only_one_wins(database):
    grant_id = await make_grant()
    a = actor(grant_id, "jti-step-up" + str(grant_id))

    async def consume(key):
        try:
            async with engine.begin() as c:
                await admin_control.consume(c, a, "refunds:create", "refund.create", "p1", key, PARAMS)
            return True
        except HTTPException:
            return False

    results = await __import__("asyncio").gather(consume("k1"), consume("k2"))
    assert sorted(results) == [False, True]
    async with engine.connect() as c:
        assert await one(c, "select uses from admin_grants where grant_id=:id", id=str(grant_id)) == {"uses": 1}


async def test_claims_cannot_create_missing_grant(database):
    """JWT grant claims are not a substitute for the durable DB grant row."""
    a = actor(uuid4())
    with pytest.raises(HTTPException) as exc:
        async with engine.begin() as c:
            await admin_control.consume(c, a, "refunds:create", "refund.create", "p1", "k1", PARAMS)
    assert exc.value.status_code == 403
