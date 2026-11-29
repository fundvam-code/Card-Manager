# Card Manager на сервере с занятым 443

Card Manager принимает HTTPS на TCP 8443. API и PostgreSQL доступны внутри сети Compose. Каталог, фото и сертификаты находятся в отдельных томах проекта `card-manager`.

## Подготовка

Проверьте, что 8443 и 8080 свободны на хосте. TCP 8443 должен быть доступен телефону. Для сертификата публичного IPv4 существующий HTTP-сервис на 80 должен перенаправлять только путь `/.well-known/acme-challenge/*` для IP-адреса на HTTP-порт 8080 этого же сервера. Отдельный Caddy на 8080 обслуживает проверку, а на 8443 — Card Manager. Существующий маршрут у сервера уже описан в его Caddyfile. Проверьте доступность маршрута снаружи при запуске. TLS-ALPN-проверка выключена, поэтому для выпуска и продления используется имеющийся HTTP-маршрут. [Документация Caddy](https://caddyserver.com/docs/caddyfile/directives/tls#acme)

Создайте отдельный файл `.env.server` по образцу `.env.server.example` с правами 600. Укажите фактический публичный IPv4 и случайный пароль PostgreSQL. Существующий `.env.server` сохраните.

## Запуск

```sh
docker compose --env-file .env.server -f compose.yaml -f compose.server.yaml config --quiet
docker compose --env-file .env.server -f compose.yaml -f compose.server.yaml up --build -d
docker compose --env-file .env.server -f compose.yaml -f compose.server.yaml ps -a
```

Убедитесь, что миграция завершилась с кодом 0 и Caddy выпустил доверенный сертификат. Выполните с другой машины `curl -fsS https://IP-СЕРВЕРА:8443/readyz`. Ожидаемый ответ — `{"status":"ready"}`.

Первую учётную запись создайте интерактивно:

```sh
docker compose --env-file .env.server -f compose.yaml -f compose.server.yaml exec api python -m card_manager.manage admin admin
```

После входа с телефона откройте «Снять книгу» и добавьте снимки. Для автоматического сохранения карточек запустите [OpenCode и обработчик на Mac](llm-mac.md#автоматическая-съёмка-через-opencode).

После изменения Caddyfile в работающей установке загрузите конфигурацию командой `docker compose --env-file .env.server -f compose.yaml -f compose.server.yaml exec -T https caddy reload --config /etc/caddy/Caddyfile`.
