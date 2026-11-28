FROM node:22-bookworm-slim AS web
WORKDIR /build
COPY web/package.json web/tsconfig.json web/index.html ./
COPY web/src ./src
RUN npm install --no-audit --no-fund && npm run build

FROM python:3.13-slim
WORKDIR /srv/card-manager
COPY pyproject.toml alembic.ini ./
COPY card_manager ./card_manager
COPY migrations ./migrations
COPY --from=web /build/dist ./web/dist
RUN pip install --no-cache-dir . && install -d -m 0700 -o 10001 -g 10001 /srv/photos
USER 10001:10001
CMD ["uvicorn", "card_manager.main:application", "--host", "0.0.0.0", "--port", "8000"]
