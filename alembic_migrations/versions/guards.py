"""Financial constraints and normalized signed hints."""

from alembic import op

revision = "bill_guards"
down_revision = "bill_cutover"


def upgrade():
    op.execute(
        "ALTER TABLE webhook_inbox ADD expected_ref text, ADD expected_amount bigint, ADD event text"
    )
    op.execute("ALTER TABLE subscriptions ADD UNIQUE(id,user_id,product_id,tariff_id)")
    op.execute(
        "ALTER TABLE orders ADD FOREIGN KEY(subscription_id,user_id,product_id,tariff_id) REFERENCES subscriptions(id,user_id,product_id,tariff_id), ADD UNIQUE(id,user_id,subscription_id,amount_minor,currency)"
    )
    op.execute(
        "ALTER TABLE payments ADD FOREIGN KEY(order_id,user_id,subscription_id,amount_minor,currency) REFERENCES orders(id,user_id,subscription_id,amount_minor,currency), ADD UNIQUE(id,order_id,subscription_id)"
    )
    op.execute(
        "ALTER TABLE applied_entitlements ADD FOREIGN KEY(payment_id,order_id,subscription_id) REFERENCES payments(id,order_id,subscription_id)"
    )
    op.execute("""CREATE FUNCTION refund_guard() RETURNS trigger LANGUAGE plpgsql AS $$
 DECLARE available bigint;
 BEGIN
 IF TG_OP='UPDATE' AND (OLD.status IN ('SUCCEEDED','FAILED') OR OLD.payment_id<>NEW.payment_id OR OLD.amount_minor<>NEW.amount_minor OR OLD.id<>NEW.id) THEN RAISE EXCEPTION 'immutable refund'; END IF;
 SELECT amount_minor INTO available FROM payments WHERE id=NEW.payment_id AND state='SUCCEEDED' FOR UPDATE;
 IF available IS NULL OR (NEW.status <> 'FAILED' AND NEW.amount_minor+(SELECT coalesce(sum(amount_minor),0) FROM refunds WHERE payment_id=NEW.payment_id AND id<>NEW.id AND status<>'FAILED')>available) THEN RAISE EXCEPTION 'refund balance'; END IF;
 RETURN NEW;
 END $$""")
    op.execute(
        "CREATE TRIGGER refund_limit BEFORE INSERT OR UPDATE ON refunds FOR EACH ROW EXECUTE FUNCTION refund_guard()"
    )


def downgrade():
    raise RuntimeError("No destructive downgrade")
