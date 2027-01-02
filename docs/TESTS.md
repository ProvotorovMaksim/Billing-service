A. python tests/baseline.py reproduced five baseline defects (git 1bcca36).
B. alembic upgrade head on fresh PostgreSQL 16 twice, one bill_cutover head. python -m pytest -q 4 passed in 7.25s.
C. Initially failed on Inbox column name, corrected to external_id. LOCAL_KAFKA=127.0.0.1:39192 python -m pytest -q --tb=short, 12 passed in 71.15s on PG16 and single Kafka 3.9.1. Dead port then real ACK, simulated process loss by lease expiration, real duplicate delivery and exactly one local subscriber mutation.
D. python -m pytest -q tests/test_banks.py --tb=short, 6 passed in 13.23s. Deterministic Token vector, HTTPX MockTransport GetState, late double payment and concurrent refund cap. No bank traffic.
E. python -m pytest -q tests/test_contract.py --tb=short, 3 passed in 11.11s. ASGI shims, projection, ownership, durable webhook and failure codes. Adjacent rollout pending.

## F. Итоговый протокол
Проверено в локальной ветке от main 1bcca36caf0649681ec21d14a90d068305b2a0a3. Этап B временно закрыл платёжные маршруты, безопасный вход восстановлен после проверки C и D. Исторический initial a2e06ff2436b не изменён. В сравнении схем обнаружили потерю уникальности ix_tariffs_name в промежуточной версии. Сохранили исходный индекс и повторили с новой чистой БД. alembic upgrade head дважды, alembic heads показывает только bill_guards. Версии пакетов зафиксированы в requirements.txt. pip check и ruff check --select F прошли.

Команда `LOCAL_KAFKA=127.0.0.1:39192 python -m pytest -q --tb=short --durations=6` завершилась с 28 passed за 208,20 с без пропусков. PostgreSQL 16.16 на отдельном Unix socket, Kafka 3.9.1 в rootless Docker, Python 3.12. Тест миграции с созданием и удалением временной базы занял 60,36 с, не оценка простоя. Первая Docker-сборка прервана после 240 с скачивания. Повтор с pip download и docker buildx build --load --build-context wheels=../wheels -f dockerfile выявил недоступный entry.sh. После COPY --chown=65532:65532 в контейнере с --network none прошли tests/test_domain.py и tests/test_transport.py, 6 passed за 5,73 с. Внутри образа проверен Alembic head. docker compose --profile test config -q прошёл. Полный Compose и GitHub Actions вместе не запускались.

В отдельном тесте после test_refund сделали pg_dump -Fc и pg_restore --exit-on-error в новую billing_restore. Совпали bill_guards, один платёж, возвраты на 12345 копеек, REFUNDED, одно применение, четыре Outbox и контрольная сумма упорядоченных payload. JSON Schema Draft 2020-12 проверена на примере и четырёх восстановленных событиях. git diff --cached --check от baseline прошёл. Локальный поиск шаблонов закрытых ключей, токенов, секретных литералов и паролей URL по 47 новым и изменённым файлам не нашёл совпадений. Это не проверка всей истории и не сертификация.

### Повторная проверка аудита
Исходные строки приведены в BASELINE.md. Все дефекты подтверждены статически, пять воспроизведены скриптом. Динамические доказательства ниже относятся к новой версии.

|ID|Результат внутри Billing|Проверка|
|---|---|---|
|B01|Исправлено, ledger.py 31–72|T01, T12|
|B02|Исправлено, auth.py 7–39, subscriptions.py, tariffs.py|T01, T18|
|B03–04|Исправлено, providers.Yoo.verify и payments.py 110–143|T03, T17|
|B05–06|Исправлено для новых операций, ledger.py 185–227,281–313. Исторические платежи в очереди сверки|T02–06|
|B07|Исправлено, ledger.py 130–227 и events.py 11–99|T06–09|
|B08|Контракт готов. Блокер в E-commerce-vpn, проверка устройств не внедрена|T18|
|B09|Исправлено для новой модели. Float остался в совместимых колонках|test_domain.py 7, T19|
|B10|Исправлено, ledger.py 73–114, providers.Yoo.create_payment|T04,T10|
|B11|Исправлено, ledger.py 130–184 и jobs.py 7–36|T12–13|
|B12|Исправлено, events.py 100–155|T07–09|
|B13|Projection проверена. Реальный переход потребителей и получение email заблокированы до отдельных PR|T16–17|
|B14|Исправлено для стенда. entry.sh, compose.yml, settings.py, main.py. Production конфигурация не проверена|test_domain.py 25, T20|
|B15|Реализованы jobs.py и worker.py. Автоматическая сверка с выпиской и неизвестный Cancel требуют данных банка|T10,T13,T15,T20|

### Матрица тестов
Пути относительно tests/. Проверки прошли в описанных границах. Используются синтетические данные.

|ID|Тест и наблюдение|
|---|---|
|T01|test_contract.py 21,60 и test_access.py 7. Подмена суммы и владельца отклонена. test_transport.py 9,62 проверяет тело запросов.|
|T02|test_banks.py 77. Неверные сумма, ссылка, магазин, валюта и ID оставили ledger пустым.|
|T03|test_banks.py 11,38,52. Публичный вектор подписи и изменённая сумма, notification, AUTHORIZED без выдачи, CONFIRMED с выдачей. Только fixtures.|
|T04|test_reliability.py 67. 24 checkout, один вызов, 409 при конфликте.|
|T05|Там же. 24 уведомления, 23 дубля, 1 применение, 2 события, ровно 30 дней.|
|T06|test_reliability.py 97. Исключение до COMMIT откатывает переход и выдачу.|
|T07|test_reliability.py 213. Недоступный порт, затем доступный брокер, платёж сохранён.|
|T08|Там же. Истёкшая аренда после ACK, две доставки одного UUID и один эффект.|
|T09|test_reliability.py 147. Пять конкурентных claim, старый lease отвергнут.|
|T10|test_reliability.py 115. UNKNOWN найден запросом сверки без повторного Init.|
|T11|test_reliability.py 190. Ранний webhook и поздняя отмена не откатили успех.|
|T12|test_reliability.py 115. Цена и срок остались исходными.|
|T13|test_reliability.py 131. Продление до 60 дней и гонка expiry с повторной покупкой.|
|T14|test_banks.py 96 и T10. Два факта, одно право, инцидент.|
|T15|test_banks.py 117,154. Один из пяти конкурентов, остаток, повтор и блокировка после timeout.|
|T16|test_reliability.py 165,213. Quarantine, offset не сдвинут при исключении, повтор безопасен.|
|T17|test_contract.py 21,60,77. Legacy, v2, проекция payment, защищённый ACK.|
|T18|test_contract.py 106 и test_access.py 7. Неоплаченный, чужой и истёкший доступ отклонён. Внешний VPN не тестировали.|
|T19|test_migration.py 6. Отказ на спорной цене, последующий upgrade дважды, сравнение столбцов, ограничений и индексов, отсутствие выдачи и повторной публикации.|
|T20|test_worker.py 5. SIGTERM для трёх ролей, восстановление аренды T08–09, локальный поиск секретов описан выше.|

### Объём и остаточные риски
Точный перечень файлов даёт git diff --name-status 1bcca36 HEAD. Слой API — main, auth, schemas, payments, tariffs, subscriptions. Домен и данные — models, db_provider, ledger, refunds и три новые ревизии. Адаптеры заменили прежние yookassa_service и kafka_producer. Асинхронная доставка — events, jobs, worker. Конфигурация и сборка — settings, .env.example, dockerfile, .dockerignore, compose.yml, entry.sh, requirements, pytest.ini и workflow. Автодеплой заменён тестовой CI в этой ветке. Тесты, аудит, контракты и инструкции находятся в tests и docs.

Высокий долг перед запуском — реальные sandbox-контракты обоих банков, восстановление непривязанных возвратов, миграция прав LEGACY, смежные PR, проверка тарифов, чеков и применимости продукта. Средний — нагрузочная проверка lock timeout, TTL, мониторинг внешнего consumer lag, read-only проверка выписок, проверка резервных копий на целевом объёме. Отдельно убрать исторический venv и обновить Graphify после согласования. Никаких изменений в соседних репозиториях. Потенциальный Telegram-токен notification-service в settings.py, kafka_consumer.py и tg_bot.py требует отзыва владельцем. Валидность не проверялась.

## ТЗ №2. Повторное ревью от 748c316

Воспроизведение в PostgreSQL на исходной версии. После таймаута Init и сверки сохранён внешний ID, но PENDING и SUCCEEDED остались без redirect_url. Legacy возвращал 202 в обоих случаях. Ни в одном полученном событии не было версии. pg_indexes подтвердил UNIQUE ix_tariffs_name(name). По коду подтверждены остальные замечания. TBank.get_refund не предоставлял однозначной сверки, ЮKassa требовала заранее известный ID, предыдущий срок отправлялся в ручной разбор. В grant ранний выход до emit терял финансовое событие, а возврат без выдачи не обновлял orders. Защита webhook ограничивалась процессом.

|Исправление|Проверка и результат|
|---|---|
|a4744fd. Независимое восстановление статуса и URL, сценарии завершения ожидания|python -m pytest -q tests/test_recovery.py tests/test_contract.py — 8 passed. Проверены потеря ответа, повторный ключ, одновременный webhook, просроченное ожидание и запрет новой попытки до отмены.|
|3b27194. Версии, курсор и повторная сверка|LOCAL_KAFKA=127.0.0.1:39192 python -m pytest -q tests/test_versions.py — 2 passed. Сто доставок одного финансового события, новое состояние до старого, настоящий Kafka и repair. Старые тесты test_reliability покрывают потерю отметки после ACK, lease и сбой consumer.|
|21a0a25. Финансовые факты и право по ADR 008|python -m pytest -q tests/test_terms.py tests/test_banks.py — 13 passed до дополнительных сценариев. Тест смены провайдера теперь требует четыре события вместо трёх и проверяет два разных успешных платежа. Один entitlement сохранён.|
|6f61f92. Возвраты по metadata, внешние факты и аудит|python -m pytest -q tests/test_banks.py tests/test_transport.py — 9 passed. tests/test_proofs.py — 4 passed до дополнительных сценариев. В полном прогоне также проверены неоднозначное сопоставление, сигнал Т-Банка и возврат обеих оплат одного заказа.|
|3db81f0. Изоляция каталога|tests/test_catalog.py — 1 passed. Два Standard, конфликт в одном продукте, сохранение прежней связи подписки.|
|633ba3a. Сетевая граница, ограниченные очереди, квоты PostgreSQL и резервирование API-ключа|Первый совместный прогон выявил lock timeout при 24 повторах. После замены последовательной блокировки на INSERT ON CONFLICT команда python -m pytest -q tests/test_reliability.py::test_concurrent tests/test_intake.py — 3 passed без изменения таймаута. Сто ложных запросов и один разрешённый одновременно, отказ при полном резерве, отдельный приоритет, карантин. Повторное подключение приложения к БД имитируется engine.dispose().|

### Итог
- Новая БД billing_test, alembic upgrade head и alembic heads — единственная вершина bill_intake. Старые ревизии без изменений. test_upgrade создаёт отдельную БД с a2e06ff2436b, спорной ценой, платежом и подпиской, повторяет обновление и сравнивает схему.
- LOCAL_KAFKA=127.0.0.1:39192 python -m pytest -q --tb=short --durations=6 — **50 passed за 275,76 с**, без пропусков. Настоящие PostgreSQL 16 и Kafka 3.9.1. Все 28 исходных тестов и 22 новых. Во время прогона общая тестовая фикстура перенесена в conftest.py после сбора тестов. Прикладной код тот же.
- docker compose --profile test config -q, docker buildx build --load --build-context wheels=../wheels -f dockerfile, запуск собранного образа с --network none и python -m pytest -q -p no:cacheprovider tests/test_domain.py tests/test_transport.py tests/test_recovery.py::test_links — 7 passed за 10,06 с. Отдельно в образе pytest --collect-only обнаружил 50 тестов. Nginx -t на изолированном конфиге с обоими include прошёл. Ruff --select F и валидация обоих примеров Draft 2020-12 прошли.
- Изменения каждого локального коммита проверяются по списку файлов и шаблонам приватных ключей, паролей, токенов, контактов и длинных строк. Найденные совпадения проверены вручную. В тестах только синтетические и демонстрационные значения. Это не аудит всей истории.
- Ветка предназначена для повторного ревью и изолированного staging с отключёнными банками. Не выполнялись push, внешняя CI, полный запуск Compose в целевой сети, операции с деньгами или изменения соседей. Не проверены реальные лимиты, цепочка proxy, согласованность внешних consumer, дежурные алерты, выписки, реальные идентификаторы операций, возвраты и восстановление URL на банковских стендах. Для включения потребуются подтверждение банка, регламент архива доказательств, отработка ручного снятия блокировки и проверки из RUNBOOK.md. Контракт GetQrState не распространять на карточные операции.

## Platform v4 integration
Run only with the disposable billing_test database and Kafka. The two added tests cover a mutable tariff after purchase, actor ownership, key caching and claim rejection. The synthetic HTTPS probe additionally verifies delegated order replay and disabled banking. No test creates production rights.

The full cold run had 49 passes, two failures and a fixture error (key insert lock timeout in test_concurrent, rollback timeout and snapshot setup timeout). The warm run passed those scenarios but timed out waiting 60 seconds for worker startup, 51 passed. Do not waive these timeouts. Repeat on a reserved runner before accepting a release. See the integration report for targeted reruns.

## Concurrent checkout regression on platform-v4

At 0d16330 both full runs failed at the api_keys unique insert.
A standalone run could pass. PostgreSQL showed up to 14 transaction-ID
waiters behind the creating transaction. With 24 buyers, the pool could
check out 5 + 10 connections. The preceding recovery tests left zero
checked out at test entry. Their replay also exposed contention on the
queue advisory lock during the 24 duplicate notifications.

Order creation reserves its key before plan and subscription locks.
Payment creation uses a separate key before locking the order, product
and subscription. Both finalize their resource before the caller commits.
The bank mock runs after commit. Local waiters now defer work while the
creator builds the resource. At READ COMMITTED, a fresh snapshot resolves
each replay. A nonblocking transaction advisory lock elects a writer on
miss. The unique constraint covers snapshot races. Continued contention
can return 503 after the five-second probe budget. Local waits can retain
pool connections. Inbox serialization is per loop and duplicate identity,
with the database still enforcing deduplication and backlog limits.

Use only disposable billing_test and an isolated Kafka broker. Run
`python -m pytest -q -p no:cacheprovider` with these selectors in order.

- `tests/test_reliability.py::test_concurrent` alone passed in 48.85s.
- `tests/test_key_contention.py tests/test_recovery.py tests/test_reliability.py::test_concurrent tests/test_reliability.py::test_rollback` passed 8/8 in 88.88s.
  SQL tracing counted one claim insert per scope in test_concurrent,
  down from 25 order attempts (including the conflicting payload) and
  24 payment attempts. The overlap tests cover commit, rollback and
  read-only replay on independent connections with a 100ms waiter lock timeout.
- Full runs use no selectors after `python -m alembic upgrade head`.
  Cold 59/59 in 663.70s. Warm 59/59 in 638.35s with the same database and broker.
