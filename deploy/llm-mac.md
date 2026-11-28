# OCR и Qwen на Intel Mac

Card Manager сначала сохраняет фото на сервере. Обработчик Mac забирает задание по HTTPS, читает текст и штрихкоды через Apple Vision, передаёт распознанный текст в локальную Qwen и возвращает черновик на сервер. Для Intel Mac с macOS 13.7.8 используется llama.cpp на CPU. Актуальный Ollama требует macOS 14 или новее. [Требования Ollama](https://docs.ollama.com/macos) · [Модель Qwen](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF)

## Один раз на сервере

В `.env.server` добавьте отдельное случайное значение `CARD_MANAGER_WORKER_TOKEN` длиной от 32 символов. Можно сгенерировать его через `openssl rand -hex 32` и перенести на Mac через доверенный канал. Храните `.env.server` с правами 600. После изменения файла перезапустите API командой серверного Compose `up -d`.

## Запуск на Mac

1. В каталоге Card Manager обновите код, затем скомпилируйте OCR. Для этого нужен Swift из Xcode Command Line Tools.

   ```sh
   cd ~/Projects/Card-Manager
   git pull --ff-only
   swiftc -O worker/ocr.swift -o worker/ocr
   worker/ocr --languages
   ```

   Для книг на русском в выводе должен быть `ru-RU`. Проверить один исходный снимок можно командой `worker/ocr /путь/к/фото.jpg`.

2. Возьмите сборку Intel (x64) из [релизов llama.cpp](https://github.com/ggml-org/llama.cpp/releases). Выполните `./llama --version`, чтобы подтвердить совместимость этой сборки с Ventura. Запустите модель из папки с распакованной сборкой. При первом запуске скачиваются веса и визуальный преобразователь.

   ```sh
   ./llama serve -hf Qwen/Qwen3-VL-2B-Instruct-GGUF:Q4_K_M \
     --alias card-manager-qwen --host 127.0.0.1 --port 11435 \
     --ctx-size 8192 --threads 4 --parallel 1 --n-gpu-layers 0 --no-mmproj-offload
   ```

3. Запустите обработчик во втором окне терминала. Введите адрес сервера и токен из `.env.server`. Храните токен в доверенном хранилище и не добавляйте его в Git. Для разового прогона в стандартном zsh на Mac введите токен без эха:

   ```zsh
   cd ~/Projects/Card-Manager
   export CARD_MANAGER_SERVER=https://IP-СЕРВЕРА:8443
   read -rs 'CARD_MANAGER_WORKER_TOKEN?Токен обработчика: '
   export CARD_MANAGER_WORKER_TOKEN
   printf '\n'
   python3 worker/run.py
   ```

4. На телефоне откройте Card Manager, выберите «Снять книгу» и загрузите фото одной книги. После отправки снимков обработчик должен забрать задание. Когда появится черновик, сверьте название, автора и ISBN по фото и сохраните карточку. Запишите время обработки и поля, которые потребовали исправления.
