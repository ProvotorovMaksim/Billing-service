"""Quiesce legacy writers first. Reject ambiguous source data before changing it."""

from alembic import op

revision = "bill_cutover"
down_revision = "bill_expand"


def upgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    op.execute("LOCK TABLE tariffs,subscriptions,payments IN ACCESS EXCLUSIVE MODE")
    for table, col in [("tariffs", "price"), ("payments", "amount")]:
        rows = (
            op.get_bind()
            .exec_driver_sql(
                f"SELECT id FROM {table} WHERE {col}::text::numeric NOT BETWEEN 0.01 AND 99999999.99 OR {col}::text::numeric <> round({col}::text::numeric,2) LIMIT 20"
            )
            .scalars()
            .all()
        )
        if rows:
            raise RuntimeError(f"Reconcile ambiguous {table} ids {rows}")
        op.execute(
            f"UPDATE {table} SET amount_minor=({col}::text::numeric * 100)::bigint WHERE amount_minor IS NULL"
        )
        op.execute(f"ALTER TABLE {table} ALTER amount_minor SET NOT NULL")
    for table in ("tariffs", "subscriptions"):
        op.execute(
            f"UPDATE {table} SET product_id=(SELECT id FROM products WHERE code='legacy') WHERE product_id IS NULL"
        )
        op.execute(f"ALTER TABLE {table} ALTER product_id SET NOT NULL")
    for table, col in [
        ("subscriptions", "start_date"),
        ("subscriptions", "end_date"),
        ("payments", "created_at"),
        ("payments", "paid_at"),
        ("tariffs", "created_at"),
    ]:
        op.execute(
            f"ALTER TABLE {table} ALTER {col} TYPE timestamptz USING {col} AT TIME ZONE 'UTC'"
        )
    op.execute("ALTER TABLE tariffs ADD CHECK(period_days BETWEEN 1 AND 3650)")
    op.execute("CREATE UNIQUE INDEX tariff_product_name ON tariffs(product_id,name)")
    op.execute("DROP INDEX ix_tariffs_name")
    op.execute("CREATE INDEX ix_tariffs_name ON tariffs(name)")
    op.execute(
        "CREATE UNIQUE INDEX active_product ON subscriptions(user_id,product_id) WHERE status='ACTIVE'"
    )
    op.execute(
        "UPDATE payments SET state='LEGACY',provider='yookassa',provider_payment_id=yookassa_payment_id,next_check=NULL WHERE state IS NULL"
    )
    op.execute(
        "INSERT INTO incidents SELECT 'verify_legacy',id::text,now() FROM payments WHERE state='LEGACY' ON CONFLICT DO NOTHING"
    )
    op.execute(
        "ALTER TABLE payments ALTER state SET NOT NULL, ADD CHECK(state='LEGACY' OR (order_id IS NOT NULL AND merchant_order_ref IS NOT NULL AND provider_idempotency_key IS NOT NULL AND provider_account_id IS NOT NULL AND provider IS NOT NULL))"
    )


def downgrade():
    raise RuntimeError("No destructive downgrade")
