#!/bin/sh
set -eu

broker="${KAFKA_READY_BROKER:-localhost:9092}"
topic="${KAFKA_READY_TOPIC:-__billing_readiness}"
token="billing-ready-$(date +%s)-$$"

# This is intentionally a real round trip.  A listening TCP socket or a
# successful metadata request is not sufficient for worker startup.
/opt/kafka/bin/kafka-topics.sh \
  --bootstrap-server "$broker" \
  --create --if-not-exists --topic "$topic" --partitions 1 --replication-factor 1 \
  >/dev/null 2>&1
printf '%s\n' "$token" | /opt/kafka/bin/kafka-console-producer.sh \
  --bootstrap-server "$broker" --topic "$topic" \
  >/dev/null 2>&1
/opt/kafka/bin/kafka-console-consumer.sh \
  --bootstrap-server "$broker" --topic "$topic" --from-beginning \
  --timeout-ms 5000 --max-messages 1 2>/dev/null | grep -Fqx "$token"
