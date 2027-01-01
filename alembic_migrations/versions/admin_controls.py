"""One-use administrative grants and append-only security audit."""

from alembic import op

revision = "bill_admin_controls"
down_revision = "bill_eligibility"


def upgrade():
    op.execute(
        """CREATE TABLE admin_grants(
            grant_id uuid PRIMARY KEY,
            operator_id int NOT NULL,
            token_jti text NOT NULL UNIQUE,
            capability text NOT NULL CHECK(capability IN ('refunds:create','refunds:reconcile','tariffs:write')),
            issued_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            revoked_at timestamptz,
            approval_ref text NOT NULL,
            created_by int NOT NULL,
            max_uses int NOT NULL DEFAULT 1 CHECK(max_uses=1),
            uses int NOT NULL DEFAULT 0 CHECK(uses>=0 AND uses<=max_uses),
            CHECK(expires_at>issued_at)
        )"""
    )
    op.execute(
        """CREATE TABLE admin_audit(
            id bigserial PRIMARY KEY,
            grant_id uuid REFERENCES admin_grants,
            operator_id int NOT NULL,
            token_jti text NOT NULL,
            capability text NOT NULL,
            operation text NOT NULL,
            resource text NOT NULL,
            idempotency_key text,
            outcome text NOT NULL,
            reason text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    op.execute(
        "CREATE INDEX admin_audit_resource_idx ON admin_audit(resource,created_at)"
    )
    op.execute(
        """CREATE FUNCTION admin_audit_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'admin audit is append-only'; END $$"""
    )
    op.execute(
        """CREATE TRIGGER admin_audit_no_update BEFORE UPDATE OR DELETE ON admin_audit
        FOR EACH ROW EXECUTE FUNCTION admin_audit_immutable()"""
    )


def downgrade():
    raise RuntimeError("Administrative audit is security history; restore an isolated database")
