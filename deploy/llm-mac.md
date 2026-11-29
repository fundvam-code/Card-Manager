# OCR и Qwen на Intel Mac

Card Manager сначала сохраняет фото на сервере. Обработчик Mac забирает задания по HTTPS, считывает текст и штрихкоды через Apple Vision и передаёт библиографический текст местной Qwen. Текущая версия Ollama для macOS требует macOS 14 или новее. На Intel Mac с macOS 13 можно проверить Ollama в контейнере с CPU или использовать llama.cpp. [Требования Ollama](https://docs.ollama.com/macos) · [Ollama в Docker](https://docs.ollama.com/docker)

## Один раз на сервере

В `.env.server` настройте отдельное случайное значение `CARD_MANAGER_WORKER_TOKEN` длиной от 32 символов, перенесите его на Mac через доверенный канал и сохраните файл с правами 600. После изменения файла поднимите серверный Compose заново. Оба конца должны использовать одинаковый токен.

## Запуск на Mac

Скомпилируйте OCR. Для этого нужен Swift из Xcode Command Line Tools.

```sh
cd ~/Projects/Card-Manager
swiftc -O worker/ocr.swift -o worker/ocr
worker/ocr --languages
```

Для книг на русском в списке должен быть `ru-RU`. Проверить один снимок можно командой `worker/ocr /путь/к/фото.jpg`.

Если на Mac доступно скачивание образов Docker, запустите Ollama на loopback. Отдельный том сохраняет модель между перезапусками.

```sh
docker run -d --name card-manager-ollama \
  -p 127.0.0.1:11434:11434 -v card-manager-ollama:/root/.ollama ollama/ollama
docker exec card-manager-ollama ollama pull qwen3-vl:2b
curl -fsS http://127.0.0.1:11434/api/tags
```

Если Ollama уже запущена на Mac, достаточно проверить наличие модели `qwen3-vl:2b`. Для llama.cpp возьмите [сборку Intel x64](https://github.com/ggml-org/llama.cpp/releases), проверьте `./llama --version` и запустите:

```sh
./llama serve -hf Qwen/Qwen3-VL-2B-Instruct-GGUF:Q4_K_M \
  --alias card-manager-qwen --host 127.0.0.1 --port 11435 \
  --ctx-size 8192 --threads 4 --parallel 1 --n-gpu-layers 0 --no-mmproj
```

Запустите обработчик во втором окне. Для Ollama используйте `CARD_MANAGER_MODEL_BACKEND=ollama`. Для llama.cpp укажите `CARD_MANAGER_MODEL_BACKEND=llama.cpp`. Пример для стандартной оболочки zsh:

```zsh
cd ~/Projects/Card-Manager
export CARD_MANAGER_SERVER=https://IP-СЕРВЕРА:8443
export CARD_MANAGER_MODEL_BACKEND=ollama
read -rs 'CARD_MANAGER_WORKER_TOKEN?Токен обработчика: '
export CARD_MANAGER_WORKER_TOKEN
printf '\n'
python3 worker/run.py
```

## Автоматическая съёмка через OpenCode

Запустите OpenCode 2.x на Mac через `opencode serve --hostname 127.0.0.1 --port 4096`. В настройках OpenCode подготовьте `book-metadata` и `book-pricing` с нужными MCP. Для каждого задания обработчик открывает новую сессию, так что инструкции скиллов можно править в их каталоге. [Настройка скиллов OpenCode](https://opencode.ai/docs/skills)

В новом окне Terminal из копии Card Manager запустите обработчик. `CARD_MANAGER_MODEL_ID` — точный ID модели из OpenCode. `CARD_MANAGER_OPENCODE_WORKSPACE` — каталог, в котором OpenCode видит оба скилла. Для скиллов из проекта Card Manager подходит `$PWD`. Обработчик запрашивает задания съёмки и читает оригиналы. Когда он запущен, достаточно нажать «Отправить на распознавание» на телефоне. Сервер сохраняет результат и фото в каталог даже при закрытой странице. При отсутствии названия и валидного ISBN откроется черновик для ручной проверки.

```bash
cd ~/Projects/Card-Manager
export CARD_MANAGER_SERVER=https://IP-СЕРВЕРА:8443
export CARD_MANAGER_MODEL_BACKEND=opencode
export CARD_MANAGER_MODEL_ID=ollama/qwen3-vl:2b
export CARD_MANAGER_OPENCODE_WORKSPACE="$PWD"
printf 'Токен обработчика: '
read -rs CARD_MANAGER_WORKER_TOKEN
printf '\nПароль OpenCode: '
read -rs OPENCODE_PASSWORD
printf '\n'
export CARD_MANAGER_WORKER_TOKEN OPENCODE_PASSWORD
python3 -m worker.run
```

Модель `ollama/qwen3-vl:2b` в примере должна быть настроена на локальный Ollama. Для облачного прогона с вымышленными данными задайте `CARD_MANAGER_MODEL_ID=opencode/big-pickle` и `CARD_MANAGER_OPENCODE_ALLOW_CLOUD=1` перед запуском worker. В этом режиме все взятые им задания передают распознанный текст в облачную модель. Снимки обрабатывает Apple Vision на Mac. Тестируйте облачный режим на очереди с разрешёнными для передачи данными.

`book-metadata` получает текст OCR и возвращает JSON с библиографией. Поддерживаются поля `title`, `author`, `publisher`, `year`, `binding`, `pages`, `isbn` и объект `книга` с русскими ключами. Для поиска цен нужен ISBN с корректной контрольной цифрой. `book-pricing` получает ISBN и состояние экземпляра. Для сохранения цены верните `offers` с полями `source`, `url`, `price_rub`, `condition` (`new` или `used`). Цены берутся из HTTPS-ссылок на конкретные предложения. Card Manager вычисляет медиану по подходящему состоянию. При отсутствии подтверждённого состояния или цен карточка сохраняется с доступной библиографией. Описание по возможности берётся из карточки того же издания, затем проверяется Open Library. Для чата с ИИ используется обработчик Ollama или llama.cpp.

## Описание и цены

Card Manager сначала использует описание из другой карточки того же издания. Затем проверяет аннотации в результатах поиска и Open Library. Qwen выбирает короткий фрагмент из найденного текста. Сохраняется ссылка или метка исходной карточки. Для описания допускается отсутствие результата. [Open Library Books API](https://openlibrary.org/dev/docs/api/books)

Для поиска предложений настройте на Mac `CARD_MANAGER_YANDEX_SEARCH_KEY` и `CARD_MANAGER_YANDEX_FOLDER` из Yandex Search API. Интеграция использует только название, ISBN, автора и данные издания. Для новых книг проверяются «Читай-город» и «Лабиринт», для подержанных — Alib и Libex. Цена из поискового результата сохраняется с датой и ссылкой. Перейдите по ссылке, чтобы проверить актуальность предложения. [Подключение Yandex Search API](https://aistudio.yandex.ru/ru/docs/search-api/operations/web-search-sync)

С телефона выберите «Снять книгу» и отправьте доступные снимки. После обработки откройте карточку и проверьте поля, описание и ссылки. Для повторной проверки после обновления модели используйте кнопку «Прогнать ИИ заново».
