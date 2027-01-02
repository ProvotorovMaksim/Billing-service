#!/bin/sh
set -eu

broker="${KAFKA_READY_BROKER:-localhost:9092}"
base="${KAFKA_READY_TOPIC:-__billing_readiness}"
suffix="$(date +%s%N)-$$-$(od -An -N4 -tu4 /dev/urandom | tr -d ' ')"
topic="${base}-${suffix}"
token="billing-ready-${suffix}"
output_file=""

case "$topic" in
  *[!a-zA-Z0-9._-]*) exit 2 ;;
esac

cleanup() {
  [ -z "$output_file" ] || rm -f "$output_file"
  timeout -k 5 5 /opt/kafka/bin/kafka-topics.sh --bootstrap-server "$broker" --delete --topic "$topic" >/dev/null 2>&1 || :
}
trap cleanup EXIT HUP INT TERM

deadline=$(( $(date +%s) + ${KAFKA_READY_TIMEOUT_SECONDS:-180} ))

run_bounded() {
  timeout -k 5 "${KAFKA_READY_COMMAND_TIMEOUT_SECONDS:-60}" "$@"
}

# This is intentionally a real round trip.  A listening TCP socket or a
# successful metadata request is not sufficient for worker startup.
created=0
while [ "$(date +%s)" -lt "$deadline" ]; do
  if run_bounded /opt/kafka/bin/kafka-topics.sh \
      --bootstrap-server "$broker" \
      --create --if-not-exists --topic "$topic" --partitions 1 --replication-factor 1 \
      >/dev/null 2>&1; then
    created=1
    break
  fi
  sleep 1
done
[ "$created" -eq 1 ] || exit 1

produced=0
while [ "$(date +%s)" -lt "$deadline" ]; do
  if printf '%s\n' "$token" | run_bounded /opt/kafka/bin/kafka-console-producer.sh \
      --bootstrap-server "$broker" --topic "$topic" >/dev/null 2>&1; then
    produced=1
    break
  fi
  sleep 1
done
[ "$produced" -eq 1 ] || exit 1

while [ "$(date +%s)" -lt "$deadline" ]; do
  # The topic is unique to this invocation, so a matching token proves that
  # this check's own message was received.  Never accept an arbitrary first
  # message from a shared readiness topic.
  output_file="$(mktemp)"
  run_bounded /opt/kafka/bin/kafka-console-consumer.sh \
      --bootstrap-server "$broker" --topic "$topic" --from-beginning \
      --timeout-ms 1000 --max-messages 10 >"$output_file" 2>/dev/null || :
  if grep -Fqx "$token" "$output_file"; then
    rm -f "$output_file"
    exit 0
  fi
  rm -f "$output_file"
done
exit 1
