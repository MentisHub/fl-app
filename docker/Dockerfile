FROM python:3.13-slim-bookworm

USER root

RUN apt-get update && apt-get install -y --no-install-recommends \
    openssh-client \
    openssl \
    curl \
    jq \
    unzip \
    ca-certificates \
    git \
    && rm -rf /var/lib/apt/lists/*

RUN GRPC_HEALTH_PROBE_VERSION=v0.4.43 && \
    curl -sSL -o /bin/grpc_health_probe \
      https://github.com/grpc-ecosystem/grpc-health-probe/releases/download/${GRPC_HEALTH_PROBE_VERSION}/grpc_health_probe-linux-amd64 && \
    chmod +x /bin/grpc_health_probe

RUN useradd -m -u 49999 -s /bin/bash app

WORKDIR /app

COPY --chown=app:app flower/framework/ /app/flower-framework/

RUN chown -R app:app /app

USER app
ENV HOME=/app
ARG TORCH_BACKEND=cpu
ARG RUNTIME_DEPENDENCY_INSTALLATION=true
LABEL mentishub.runtime-dependency-installation=${RUNTIME_DEPENDENCY_INSTALLATION}
ENV UV_TORCH_BACKEND=${TORCH_BACKEND}
ENV UV_CACHE_DIR=/tmp/uv-cache
WORKDIR /app/flower-framework
RUN rm -rf .venv && pip install --user --no-cache-dir -e .

USER root

COPY --chown=app:app fl-app/docker/scripts/*.sh /usr/local/bin/
COPY --chown=app:app fl-app/bake-deps.txt /tmp/bake-deps.txt

RUN pip install --no-cache-dir \
    --index-url "https://download.pytorch.org/whl/${TORCH_BACKEND}" \
    torch==2.11.0 torchvision==0.26.0 && \
    pip install --no-cache-dir -r /tmp/bake-deps.txt && rm /tmp/bake-deps.txt

RUN chmod +x /usr/local/bin/*.sh && \
    mkdir -p /app/certs /app/.cache/uv && \
    mkdir -p /app/.flwr/apps && \
    mkdir -p /app/.flwr/state && \
    chown -R app:app /app/certs /app/.cache /app/.flwr && \
    chmod -R 755 /app/.flwr

USER app

ENV PATH="/app/.local/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
  CMD grpc_health_probe -addr=localhost:9099 || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
