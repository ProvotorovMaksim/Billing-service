from alembic import op

revision = "bill_eligibility"
down_revision = "bill_intake"


def upgrade():
    op.execute(
        "ALTER TABLE orders ADD COLUMN plan_max_devices integer, ADD COLUMN plan_features text, ADD COLUMN plan_months integer"
    )


def downgrade():
    raise RuntimeError("Preserve historical terms")
