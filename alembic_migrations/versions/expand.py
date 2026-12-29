"""Additive schema. Old columns remain authoritative until cutover."""

from alembic import op

revision = "bill_expand"
down_revision = "a2e06ff2436b"


def upgrade():
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(statement)


def downgrade():
    raise RuntimeError("Financial history: restore to isolated database instead")


DDL = """
CREATE TABLE products(id serial PRIMARY KEY, code text UNIQUE NOT NULL, name text NOT NULL, active boolean NOT NULL DEFAULT true, provider text NOT NULL DEFAULT 'yookassa' CHECK(provider in ('yookassa','tbank')));
INSERT INTO products(code,name) VALUES ('legacy','Legacy');
ALTER TABLE tariffs ADD product_id int REFERENCES products, ADD amount_minor bigint CHECK(amount_minor BETWEEN 1 AND 9999999999), ADD currency text NOT NULL DEFAULT 'RUB' CHECK(currency='RUB'), ADD version int NOT NULL DEFAULT 1, ADD active boolean NOT NULL DEFAULT true, ADD max_devices int, ADD duration_months int, ADD features text;
ALTER TABLE subscriptions ADD product_id int REFERENCES products, ADD verified boolean NOT NULL DEFAULT false, ADD updated_at timestamptz NOT NULL DEFAULT now();
CREATE TABLE orders(
 id uuid PRIMARY KEY,user_id int NOT NULL,product_id int NOT NULL REFERENCES products,subscription_id int NOT NULL REFERENCES subscriptions,tariff_id int NOT NULL REFERENCES tariffs,
 version int NOT NULL, name text NOT NULL, period_days int NOT NULL CHECK(period_days BETWEEN 1 AND 3650),amount_minor bigint NOT NULL CHECK(amount_minor BETWEEN 1 AND 9999999999),currency text NOT NULL CHECK(currency='RUB'),
 status text NOT NULL DEFAULT 'CREATED' CHECK(status IN ('CREATED','PAYMENT_PENDING','PAID','REFUND_PENDING','PARTIAL','REFUNDED','CANCELLED','EXPIRED')),created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now());
ALTER TABLE payments ADD order_id uuid REFERENCES orders, ADD provider text, ADD provider_account_id text, ADD provider_payment_id text, ADD merchant_order_ref text UNIQUE, ADD provider_idempotency_key uuid UNIQUE, ADD amount_minor bigint CHECK(amount_minor BETWEEN 1 AND 9999999999), ADD currency text NOT NULL DEFAULT 'RUB' CHECK(currency='RUB'), ADD state text CHECK(state IN ('INIT_PENDING','UNKNOWN','PENDING','AUTHORIZED','SUCCEEDED','FAILED','CANCELLED','LEGACY')), ADD provider_status text, ADD redirect_url text, ADD updated_at timestamptz NOT NULL DEFAULT now(), ADD next_check timestamptz DEFAULT now(), ADD checks int NOT NULL DEFAULT 0, ADD UNIQUE(provider,provider_account_id,provider_payment_id);
CREATE UNIQUE INDEX one_open ON payments(order_id) WHERE state IN ('INIT_PENDING','UNKNOWN','PENDING','AUTHORIZED');
CREATE TABLE applied_entitlements(payment_id int PRIMARY KEY REFERENCES payments, order_id uuid UNIQUE NOT NULL REFERENCES orders, subscription_id int NOT NULL REFERENCES subscriptions, applied_at timestamptz NOT NULL DEFAULT now(), through_at timestamptz NOT NULL);
CREATE TABLE api_keys(subject int NOT NULL, scope text NOT NULL, key text NOT NULL, request_hash text NOT NULL, resource text NOT NULL, created_at timestamptz DEFAULT now(),PRIMARY KEY(subject,scope,key));
CREATE TABLE refunds(id uuid PRIMARY KEY,payment_id int NOT NULL REFERENCES payments,amount_minor bigint NOT NULL CHECK(amount_minor>0),reason text NOT NULL,actor int NOT NULL,status text NOT NULL CHECK(status IN ('PENDING','UNKNOWN','SUCCEEDED','FAILED')),external_ref text,created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),next_check timestamptz DEFAULT now(),checks int NOT NULL DEFAULT 0, UNIQUE(payment_id,external_ref));
CREATE UNIQUE INDEX refund_inflight ON refunds(payment_id) WHERE status IN ('PENDING','UNKNOWN');
CREATE TABLE webhook_inbox(id bigserial PRIMARY KEY,provider text NOT NULL,account text NOT NULL,dedup_key text NOT NULL, external_id text NOT NULL,kind text NOT NULL, status text NOT NULL DEFAULT 'NEW',received_at timestamptz NOT NULL DEFAULT now(), processed_at timestamptz,attempts int NOT NULL DEFAULT 0,duplicates bigint NOT NULL DEFAULT 0,last_error text,next_check timestamptz DEFAULT now(),UNIQUE(provider,account,dedup_key));
CREATE TABLE outbox_events(event_id uuid PRIMARY KEY,event_type text NOT NULL,schema_version integer NOT NULL DEFAULT 1,aggregate_type text NOT NULL,aggregate_id text NOT NULL,seq bigserial UNIQUE,topic text NOT NULL,payload jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),published_at timestamptz,attempts integer NOT NULL DEFAULT 0,next_retry_at timestamptz NOT NULL DEFAULT now(),lease_owner uuid,lease_until timestamptz,last_error text);
CREATE INDEX due_outbox ON outbox_events(next_retry_at,seq) WHERE published_at IS NULL;
CREATE INDEX ordered_outbox ON outbox_events(aggregate_id,seq) WHERE published_at IS NULL;
CREATE INDEX due_payment ON payments(next_check) WHERE next_check IS NOT NULL;
CREATE INDEX due_refund ON refunds(next_check) WHERE next_check IS NOT NULL;
CREATE INDEX due_hook ON webhook_inbox(next_check) WHERE next_check IS NOT NULL;
CREATE TABLE incidents(kind text,resource text,created_at timestamptz DEFAULT now(),PRIMARY KEY(kind,resource));
CREATE TABLE consumer_inbox(consumer_name text,event_id uuid,created_at timestamptz DEFAULT now(),PRIMARY KEY(consumer_name,event_id));
CREATE TABLE quarantine(consumer_name text,digest text,created_at timestamptz DEFAULT now(),PRIMARY KEY(consumer_name,digest))
"""
