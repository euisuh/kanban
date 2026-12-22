FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KANBAN_HOST=0.0.0.0 \
    KANBAN_PORT=8080 \
    KANBAN_DATA_ROOT=/data \
    KANBAN_DATA=/data/board.json \
    KANBAN_UPLOADS=/data/.uploads

WORKDIR /app

COPY app ./app

RUN useradd --create-home --uid 10001 --user-group kanban \
    && mkdir -p /data \
    && chown -R kanban:kanban /data /app

USER kanban

EXPOSE 8080

HEALTHCHECK CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ['KANBAN_PORT'] + '/healthz', timeout=3).close()"

CMD ["python", "-m", "app.server"]
