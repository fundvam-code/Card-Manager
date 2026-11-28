FROM python:3.13-slim
WORKDIR /srv/card-manager
COPY pyproject.toml alembic.ini ./
COPY card_manager ./card_manager
COPY migrations ./migrations
RUN pip install --no-cache-dir .
USER 10001:10001
CMD ["uvicorn", "card_manager.main:application", "--host", "0.0.0.0", "--port", "8000"]
