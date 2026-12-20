FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MOCK_AWS=true \
    USE_SQLITE=true \
    SQLITE_DB_PATH=/app/data/fog_mode.db \
    PORT=8000

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend ./backend
COPY tools ./tools
COPY .env.example ./.env.example

RUN mkdir -p /app/data

EXPOSE 8000

CMD ["sh", "-c", "uvicorn local_server:app --app-dir backend --host 0.0.0.0 --port ${PORT:-8000}"]
