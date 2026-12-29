from alembic import op

revision = "bill_intake"
down_revision = "bill_catalog"


def upgrade():
    op.execute("ALTER TABLE webhook_inbox ADD priority boolean NOT NULL DEFAULT false")
    op.execute(
        "CREATE INDEX hook_queue ON webhook_inbox(provider,priority,next_check) WHERE status='NEW'"
    )
    op.execute(
        "CREATE TABLE budgets(scope text PRIMARY KEY,stamp timestamptz NOT NULL,n int NOT NULL,denied bigint NOT NULL DEFAULT 0)"
    )


def downgrade():
    raise RuntimeError("preserve audit")
