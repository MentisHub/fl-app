#!/bin/sh
set -e

CERTS_DIR="${CERTS_DIR:-/app/certs}"
FLWR_CERTS_DIR="${HOME}/.flwr/certificates"

log() { echo "[entrypoint] $*"; }

log "starting Flower node initialization"

log "running bootstrap..."
/usr/local/bin/bootstrap.sh

log "downloading and installing FAB..."
/usr/local/bin/download-fab.sh

log "copying certificates to Flower directory"
mkdir -p "$FLWR_CERTS_DIR"
cp "${CERTS_DIR}/mentishub-root-ca.crt" "$FLWR_CERTS_DIR/ca.crt"
cp "${CERTS_DIR}/node.crt" "$FLWR_CERTS_DIR/client.crt"
cp "${CERTS_DIR}/node.key" "$FLWR_CERTS_DIR/client.key"

if [ "${ENABLE_CERT_RENEWAL:-true}" = "true" ]; then
  log "starting certificate renewal process in background"
  export CERTS_DIR
  /usr/local/bin/renew-certs.sh &
fi

if [ "${ENABLE_FAB_MONITORING:-true}" = "true" ]; then
  log "starting FAB monitoring process in background"
  export BACKEND_URL CERTS_DIR FAB_INSTALL_DIR FAB_CHECK_INTERVAL_SECONDS
  /usr/local/bin/monitor-fab.sh &
fi

log "initialization complete, starting Flower service: $@"
exec "$@"
