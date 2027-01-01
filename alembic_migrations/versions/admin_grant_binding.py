"""Bind administrative grants to one exact operation and parameter digest."""
from alembic import op

revision = "admin_grant_binding"
down_revision = "bill_admin_controls"


def upgrade():
    op.execute("alter table admin_grants add column operation text not null default ''")
    op.execute("alter table admin_grants add column resource text not null default ''")
    op.execute("alter table admin_grants add column params_sha256 text not null default ''")


def downgrade():
    raise RuntimeError("Grant binding is security history")
