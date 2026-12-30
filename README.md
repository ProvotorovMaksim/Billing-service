# Billing-service
Локальная ветка разработки. Внешние платежи выключены. Проект не готов к работе с деньгами.

## Проверка
Python 3.12, PostgreSQL 16, Kafka 3.9.1. Используйте отдельную виртуальную среду, игнорируйте исторический venv в Git. Для одноразового Compose используйте новый проект без работающих workers. Тесты очищают billing_test и создают временную базу. Не направляйте их в общую сеть.

```sh
export POSTGRES_PASSWORD=$(openssl rand -hex 24)
export COMPOSE_PROJECT_NAME=billing-check
docker compose --profile test config -q
docker compose build tests
docker compose run --rm tests
docker compose down -v   # только в одноразовом тестовом проекте
```

Локальный демостенд запускается в другом проекте командой `docker compose -p billing-demo up --build` с тем же экспортом пароля. Порт 127.0.0.1:8008. В compose имена БД и адрес Kafka заданы для изолированной сети. JWT_PUBLIC_KEY — PEM с литералами backslash-n либо переносами. Для входа нужен также JWT_ISSUER и JWT_AUDIENCE. Без настройки авторизации доступны публичное чтение и health. Настройки банков в тестовый Compose не передаются.

Для отдельных процессов задайте переменные из .env.example через окружение. Установите requirements.txt, выполните один раз `alembic upgrade head`, затем запустите `uvicorn main:app --host 127.0.0.1 --port 8008 --no-access-log --no-proxy-headers` и отдельно `python worker.py publish`, `python worker.py reconcile`, `python worker.py expire`. Для тестов вне Docker нужны PYTHONPATH=., BILLING_TEST=yes, DATABASE_URL с БД billing_test, LOCAL_KAFKA=127.0.0.1:39192. Запуск `python -m pytest -q`. Без LOCAL_KAFKA интеграция с брокером пропускается.

## HTTP
RS256 Bearer с положительным sub, exp, iss, aud. Роль user по умолчанию. Заголовок X-User-Id игнорируется.

|Маршрут|Поведение|
|---|---|
|GET /tariffs и /tariffs/, /tariffs/{id}|Публичный каталог. Старые name, price в рублях, period_days, description сохранены.|
|POST /tariffs/|Только admin. Цена до двух знаков.|
|POST /subscriptions/|user_id, tariff_id. Возвращает также id. Создание не выдаёт права.|
|GET /subscriptions/{id}, /subscriptions/user/{user_id}?product_id=1|Владелец или admin. По пользователю доступен и service, возвращается только действующая подписка.|
|POST /create/|Старые subscription_id, user_id, amount и order_id. Последний служит ключом. Успех возвращает order_id и confirmation_url.|
|POST /payments|user_id и tariff_id. Ответ payment_id внешней строкой, amount числом, redirect_url.|
|POST /api/v2/orders|Тело {"tariff_id":1}. Вернётся заказ с UUID id и snapshot.|
|POST /api/v2/orders/{id}/payments|Без тела. Возвращает внутренний числовой id, provider_payment_id, state, redirect_url.|
|GET /api/v2/payments/{id}|Чтение локального состояния с проверкой владельца.|
|POST /api/v2/payments/{id}/refunds|Только admin. Тело {"amount_minor":100,"reason":"customer_request"}.|
|GET /api/v2/entitlements/{product_id}/{user_id}|Только service или admin. Доступ разрешает только 200 с active=true и совпадающими идентификаторами.|
|POST https://HOST/webhooks/yookassa и /webhook|ЮKassa. Только notification с event и object.id. Плоский формат и опечатка отклоняются.|
|POST https://HOST/webhooks/tbank|Т-Банк. JSON, проверка Token. 200 OK после фиксации Inbox.|
|GET /health/live, /health/ready, /internal/metrics|Процесс, версия БД и защищённые агрегаты.|

Для /payments и всех POST v2 обязателен Idempotency-Key (1–128 печатных ASCII без пробелов). Сохраняйте его на клиенте до первого вызова и повторяйте с теми же данными. Иначе 409 при конфликте. Для старых форм 202 означает ожидание, опрашивайте GET /api/v2/payments/{id}. Не выдавайте доступ по redirect. Непустые промокоды пока отклоняются. Ограничения см. [соседние сервисы](docs/INTEGRATIONS.md), [ADR](docs/ADR.md), [операции](docs/RUNBOOK.md), [отчёт](docs/TESTS.md), [OpenAPI](docs/openapi.json).

## Изменения для повторного ревью

Новый head Alembic — bill_intake. Применяйте миграции до запуска workers. Настройте [входящий трафик](docs/RUNBOOK.md) до подключения уведомлений. По умолчанию список доверенных прокси пустой. В тестовом Compose банки выключены. Для стенда с банками требуется отдельная конфигурация.

- GET /tariffs и /tariffs/ принимают product_id, по умолчанию 1. Идентификатор тарифа остаётся глобальным.
- Для v2 и незавершённых legacy-ответов читайте next_action. При reconciling старый POST возвращает 202 и Retry-After. Опрашивайте GET /api/v2/payments/{id}. При continue_payment используйте redirect_url. У старого успешного checkout сохранена исходная форма ответа. При paid завершите UI и проверьте право отдельно. При await_capture дождитесь списания. При await_bank_closure нет доступной ссылки, дождитесь закрытия в банке. При contact_support передайте внутренний id оператору. При retry_order клиент может явно создать попытку по тому же order_id с новым ключом через v2. Даже при потере ответа не создавайте другой заказ автоматически.
- GET /api/v2/subscriptions/{id}/snapshot возвращает актуальное состояние для service/admin, включая истечение и версию. POST /api/v2/payments/{id}/refunds/reconcile доступен только admin с Idempotency-Key. См. [регламент](docs/RUNBOOK.md).

## Optional v4 resource server
Only for isolated integration. Keep AUTH_PROFILE=pinned on the original instance. A separate TLS instance uses AUTH_PROFILE=v4, JWT_ISSUER (HTTPS origin), JWT_CA_FILE and REVOKED_KIDS (space separated). Validate downstream caller scopes, products and ownership. No fallback to the pinned verifier. The direct service must receive HTTPS. Keep banks off. No privileged operations outside synthetic tests. See docs/openapi-v4.json and ADR 009.

Apply alembic upgrade head on the separate database. bill_eligibility adds nullable order limits. Preserve historical terms. Missing limits must not authorize new provisioning. Roll back via compatible binaries or a verified restore, never a destructive downgrade.
