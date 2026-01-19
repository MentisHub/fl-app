FROM flwr/superexec:1.25.0

USER root

RUN apt-get update && \
    apt-get install -y \
      curl \
      openssh-client \
      openssl \
      jq \
      unzip \
    && rm -rf /var/lib/apt/lists/*

RUN GRPC_HEALTH_PROBE_VERSION=v0.4.43 && \
    curl -fsSL -o /bin/grpc_health_probe \
      https://github.com/grpc-ecosystem/grpc-health-probe/releases/download/${GRPC_HEALTH_PROBE_VERSION}/grpc_health_probe-linux-amd64 && \
    chmod +x /bin/grpc_health_probe

COPY docker/scripts/bootstrap.sh /usr/local/bin/bootstrap.sh
COPY docker/scripts/download-fab.sh /usr/local/bin/download-fab.sh
COPY docker/scripts/renew-certs.sh /usr/local/bin/renew-certs.sh
COPY docker/scripts/entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod +x /usr/local/bin/bootstrap.sh && \
    chmod +x /usr/local/bin/download-fab.sh && \
    chmod +x /usr/local/bin/renew-certs.sh && \
    chmod +x /usr/local/bin/entrypoint.sh && \
    mkdir -p /app/certs && \
    chown -R app:app /app/certs

USER app

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
  CMD grpc_health_probe -addr=localhost:9099 || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["flower-superexec"]
