"""Negative and positive authorization checks for sensitive admin routes.

These tests deliberately use synthetic claims only.  They do not provision an
administrator or call a payment provider.  The production guard remains
closed: admin actors are accepted only in the test profile with BANK_MODE=off.
"""

import pytest
from fastapi import HTTPException

from auth import resource_actor


REFUND = "/api/v2/payments/{id}/refunds"
RECONCILE = "/api/v2/payments/{id}/refunds/reconcile"


def claims(*, scope, token_kind="admin", client_id="control-center"):
    return {
        "sub": "7",
        "client_id": client_id,
        "token_kind": token_kind,
        "scope": scope,
        "products": [1],
        "amr": ["webauthn"],
        "acr": "urn:pac:admin:webauthn",
        "grant_id": "00000000-0000-0000-0000-000000000007",
        "operator_id": "7",
        "roles": ["Owner"],
        "act": {"sub": "svc:control-center"},
        "operation": "refund.create",
        "resource": "payment-1",
        "params_sha256": "0" * 64,
    }


def denied(claim, method, path):
    with pytest.raises(HTTPException) as exc:
        resource_actor(claim, method, path)
    assert exc.value.status_code == 403


def test_refund_and_reconcile_are_separate_capabilities(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("BANK_MODE", "off")

    refund_actor = resource_actor(
        claims(scope="billing:refunds:create"), "POST", REFUND
    )
    assert refund_actor.role == "admin"
    denied(claims(scope="billing:refunds:create"), "POST", RECONCILE)

    reconcile_actor = resource_actor(
        claims(scope="billing:refunds:reconcile"), "POST", RECONCILE
    )
    assert reconcile_actor.role == "admin"
    denied(claims(scope="billing:refunds:reconcile"), "POST", REFUND)


@pytest.mark.parametrize(
    "claim",
    [
        claims(scope="billing:refunds:create", token_kind="user", client_id="e-commerce"),
        claims(scope="billing:refunds:create", client_id="e-commerce"),
        claims(scope="billing:refunds:create", client_id="operations", token_kind="service"),
        claims(scope="billing:refunds:reconcile"),
    ],
)
def test_refund_route_rejects_wrong_actor_or_scope(monkeypatch, claim):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("BANK_MODE", "off")
    denied(claim, "POST", REFUND)


def test_admin_guard_is_closed_outside_test_bank_off(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("BANK_MODE", "off")
    denied(claims(scope="billing:refunds:create"), "POST", REFUND)


def test_admin_requires_step_up_claims(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("BANK_MODE", "off")
    for missing in ({"amr": []}, {"acr": "urn:platform:password"}, {"grant_id": "not-a-uuid"}, {"act": {"sub": "svc:other"}}):
        claim = claims(scope="billing:refunds:create")
        claim.update(missing)
        denied(claim, "POST", REFUND)

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("BANK_MODE", "live")
    denied(claims(scope="billing:refunds:create"), "POST", REFUND)
