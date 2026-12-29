from alembic import op

revision = "bill_finance"
down_revision = "bill_versions"


def upgrade():
    op.execute(
        "ALTER TABLE applied_entitlements ADD effective_start timestamptz, ADD effective_end timestamptz, ADD revoked_at timestamptz"
    )
    op.execute(
        """UPDATE applied_entitlements a SET effective_end=through_at,effective_start=through_at-o.period_days*interval '24 hours' FROM orders o WHERE o.id=a.order_id AND NOT EXISTS (SELECT 1 FROM applied_entitlements b JOIN refunds r ON r.payment_id=b.payment_id WHERE b.subscription_id=a.subscription_id AND r.status='SUCCEEDED')"""
    )
    op.execute(
        """CREATE TABLE refund_proofs(refund_id uuid PRIMARY KEY REFERENCES refunds,provider text NOT NULL,account text NOT NULL,operation text NOT NULL,source text NOT NULL,evidence text NOT NULL,operator_id int,recorded_at timestamptz NOT NULL DEFAULT now(),unique(provider,account,operation))"""
    )
    op.execute("ALTER TABLE payments ADD refund_review boolean NOT NULL DEFAULT false")


def downgrade():
    raise RuntimeError("preserve audit")
