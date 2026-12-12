FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TOKEN_CONSOLE_DATA_DIR=/data \
    TOKEN_CONSOLE_PORT=8002

WORKDIR /app

COPY token-console/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY token-console/ /app/

RUN useradd --create-home --uid 10001 everyoneapi \
    && mkdir -p /data \
    && chown -R everyoneapi:everyoneapi /app /data

USER everyoneapi

VOLUME ["/data"]
EXPOSE 8002

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/healthz', timeout=3)"

CMD ["python", "-u", "token_dash.py"]
