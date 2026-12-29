"""Subscription cursor and durable repair requests."""

from alembic import op

revision = "bill_versions"
down_revision = "bill_guards"


def upgrade():
    op.execute(
        "ALTER TABLE subscriptions ADD aggregate_version bigint NOT NULL DEFAULT 0 CHECK(aggregate_version>=0)"
    )
    op.execute(
        "CREATE TABLE subscription_cursor(consumer_name text,sid int,version bigint NOT NULL DEFAULT 0,repair boolean NOT NULL DEFAULT false, PRIMARY KEY(consumer_name,sid))"
    )


def downgrade():
    raise RuntimeError("preserve delivery history")
