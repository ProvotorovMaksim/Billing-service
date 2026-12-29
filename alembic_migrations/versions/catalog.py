"""Existing tariff_product_name remains the unique constraint."""

from alembic import op

revision = "bill_catalog"
down_revision = "bill_finance"


def upgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    op.execute("DROP INDEX ix_tariffs_name")
    op.execute("CREATE INDEX ix_tariffs_name ON tariffs(name)")


def downgrade():
    op.execute("DROP INDEX ix_tariffs_name")
    op.execute("CREATE UNIQUE INDEX ix_tariffs_name ON tariffs(name)")
