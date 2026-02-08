#!/usr/bin/env bash
set -e

SCRIPT_NAME="entrypoint"
CERTS_DIR="${CERTS_DIR:-/app/certs}"

log() { echo "[$SCRIPT_NAME] $*"; }

log "starting Flower node initialization"

log "generating EC keys..."
/usr/local/bin/generate-ec-keys.sh

log "running bootstrap..."
/usr/local/bin/bootstrap.sh

if [ "${ENABLE_NODE_SYNC:-true}" = "true" ]; then
  log "starting node sync process in background"
  export BACKEND_URL CERTS_DIR FAB_INSTALL_DIR SYNC_INTERVAL_SECONDS
  /usr/local/bin/node-sync.sh &
fi

log "initialization complete, starting Flower service: $@"
exec "$@"
