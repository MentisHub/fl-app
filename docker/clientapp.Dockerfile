FROM python:3.13-slim-bookworm

USER root

RUN apt-get update && apt-get install -y --no-install-recommends \
    openssh-client \
    openssl \
    curl \
    jq \
    unzip \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN GRPC_HEALTH_PROBE_VERSION=v0.4.43 && \
    curl -sSL -o /bin/grpc_health_probe \
      https://github.com/grpc-ecosystem/grpc-health-probe/releases/download/${GRPC_HEALTH_PROBE_VERSION}/grpc_health_probe-linux-amd64 && \
    chmod +x /bin/grpc_health_probe

RUN pip install --no-cache-dir flwr==1.25.0

RUN useradd -m -u 49999 -s /bin/bash app

COPY docker/scripts/*.sh /usr/local/bin/

RUN chmod +x /usr/local/bin/*.sh && \
    mkdir -p /app/certs && \
    mkdir -p /app/.flwr/apps && \
    chown -R app:app /app/certs && \
    chown -R app:app /app/.flwr

USER app
WORKDIR /app

ENV PATH="/home/app/.local/bin:${PATH}"

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
  CMD grpc_health_probe -addr=localhost:9099 || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["flower-supernode", "--isolation", "subprocess", "--health-server-address", "0.0.0.0:9099"]
