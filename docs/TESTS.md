A. python tests/baseline.py reproduced five baseline defects (git 1bcca36).
B. alembic upgrade head on fresh PostgreSQL 16 twice, one bill_cutover head. python -m pytest -q 4 passed in 7.25s.
C. Initially failed on Inbox column name, corrected to external_id. LOCAL_KAFKA=127.0.0.1:39192 python -m pytest -q --tb=short, 12 passed in 71.15s on PG16 and single Kafka 3.9.1. Dead port then real ACK, simulated process loss by lease expiration, real duplicate delivery and exactly one local subscriber mutation.
D. python -m pytest -q tests/test_banks.py --tb=short, 6 passed in 13.23s. Deterministic Token vector, HTTPX MockTransport GetState, late double payment and concurrent refund cap. No bank traffic.
E. python -m pytest -q tests/test_contract.py --tb=short, 3 passed in 11.11s. ASGI shims, projection, ownership, durable webhook and failure codes. Adjacent rollout pending.
