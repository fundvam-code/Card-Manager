# Card Manager

Основа серверной части для учёта книг и подготовки объявлений Авито. Требования и порядок работ описаны в [плане проекта](PROJECT_PLAN.md), состояние этапов — в [TASKS.md](TASKS.md).

## Локальный стенд

1. Скопируйте `.env.example` в `.env` и задайте отдельный пароль для тестовой БД.
2. Выполните `docker compose up --build -d`. Compose запускает отдельный PostgreSQL, применяет миграции и поднимает API.
3. Проверьте `curl -fsS http://127.0.0.1:8096/healthz` и `curl -fsS http://127.0.0.1:8096/readyz`. При другом `CARD_MANAGER_HTTP_PORT` подставьте выбранный порт.
4. Создайте локальную учётную запись командой `docker compose exec api python -m card_manager.manage admin admin`. Пароль вводится в терминале без эха. Доступные роли — `manager`, `senior_manager` и `admin`.
5. Откройте документацию API на `http://127.0.0.1:8096/docs`. Для входа используйте `POST /auth/login`, для выхода — `POST /auth/logout` с заголовком `X-Card-Manager-Request: 1`.

Тестовый API слушает loopback. База доступна только внутри сети Compose. Режим `CARD_MANAGER_COOKIE_SECURE=false` предназначен для локальной проверки по HTTP. Перед внешним доступом требуется HTTPS, защищённая cookie и ограничение частоты попыток входа.

## Проверки

```sh
docker compose --env-file .env.example config --quiet
python -m pip install -e '.[test]'
python -m pytest
```

Тесты HTTP используют отдельные временные базы SQLite. Проверка штатных миграций и запуска PostgreSQL выполняется отдельно на чистом Compose-стенде.
