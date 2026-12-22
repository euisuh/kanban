FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KANBAN_HOST=0.0.0.0 \
    KANBAN_PORT=8080 \
    KANBAN_DATA=/data/board.json

WORKDIR /app

COPY app ./app

RUN useradd --create-home --uid 10001 --user-group kanban \
    && mkdir -p /data \
    && chown -R kanban:kanban /data /app

USER kanban

EXPOSE 8080

HEALTHCHECK CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ['KANBAN_PORT'] + '/healthz', timeout=3).close()"

CMD ["python", "-m", "app.server"]
