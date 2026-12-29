# Audit 1bcca36 (main)
No root AGENTS, own tests or CI test job. README describes subscription support. PROJECT_REVIEW references 7059087, Graphify counts 12 source files. Rechecked against Git source. Evidence lines below refer to 1bcca36.
|Finding|Confirmed evidence|
|---|---|
|B01,02|payments.py:21–36, subscriptions.py:11–72, tariffs.py:24, main.py:8–10. User controls amount and identity, no roles|
|B03–06|payments.py:47–64 typo and no bank read, schemas.py:12–14 flat input, db_provider.py:89–103 PK lookup|
|B07,11|db_provider.py:49,65,77–103 commits inside helpers, new start and current plan. payments.py:60 send after commit|
|B08|E-commerce-vpn 036d792 routers/api.py:144,177–205 fake profile and missing paid guard|
|B09,10|models.py:18–55 and schemas.py:7 float, naive dates. yookassa_service.py:26 random per call|
|B12,13|kafka_producer.py:23–40 dynamic f-string format, blocking flush, ignored errors. notification-service 5162b5a kafka_consumer.py:19,89 expects payment_success. Monorepo cross-check in INTEGRATIONS.md|
|B14,15|settings.py:4–16, compose.yml:15–28, entry.sh:6–20 incomplete mapping and replica migrations. No recovery workers in tracked app files|
Threats include forged identity and notifications, duplicate charge after lost reply, concurrent refunds, stale rights, poison data and producer crash. Trust only verified identity, configured bank read and committed Postgres state. Treat all broker input as untrusted. Do not grant service solely from an event.
