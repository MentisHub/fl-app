FROM python:3.13-slim-bookworm

RUN useradd -m -u 49999 -s /bin/bash app

RUN pip install --no-cache-dir \
    "opentelemetry-api>=1.40.0" \
    "opentelemetry-sdk>=1.40.0" \
    "opentelemetry-exporter-otlp-proto-http>=1.40.0"

COPY --chown=app:app agent.py /app/agent.py

USER app
ENV HOME=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

ENTRYPOINT ["python3", "/app/agent.py"]
