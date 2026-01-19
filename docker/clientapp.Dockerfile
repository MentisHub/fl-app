FROM python:3.13-slim-bookworm

USER root

# Install system dependencies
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

# Install Flower
RUN pip install --no-cache-dir flwr==1.25.0

# Create app user
RUN useradd -m -u 49999 -s /bin/bash app

# Copy custom scripts
COPY docker/scripts/bootstrap.sh /usr/local/bin/bootstrap.sh
COPY docker/scripts/renew-certs.sh /usr/local/bin/renew-certs.sh
COPY docker/scripts/download-fab.sh /usr/local/bin/download-fab.sh
COPY docker/scripts/entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod +x /usr/local/bin/bootstrap.sh && \
    chmod +x /usr/local/bin/renew-certs.sh && \
    chmod +x /usr/local/bin/download-fab.sh && \
    chmod +x /usr/local/bin/entrypoint.sh && \
    mkdir -p /app/certs && \
    mkdir -p /app/.flwr/apps && \
    chown -R app:app /app/certs && \
    chown -R app:app /app/.flwr

USER app
WORKDIR /app

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
  CMD grpc_health_probe -addr=localhost:9099 || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["flower-supernode", "--isolation", "subprocess", "--health-server-address", "0.0.0.0:9099"]
