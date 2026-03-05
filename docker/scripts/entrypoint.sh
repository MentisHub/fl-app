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

log "initialization complete, starting Flower service: $@"
exec "$@"
