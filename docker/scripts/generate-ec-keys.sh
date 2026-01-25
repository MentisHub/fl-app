#!/bin/bash
set -e

CERTS_DIR="${CERTS_DIR:-/app/certs}"
EC_PRIVATE_KEY="${CERTS_DIR}/ec_private.key"
EC_PUBLIC_KEY="${CERTS_DIR}/ec_private.key.pub"
EC_PUBLIC_KEY_PEM="${CERTS_DIR}/ec_public.pem"

log() { echo "[ec-keys] $*"; }
log_error() { echo "[ec-keys] ERROR: $*" >&2; }

generate_ec_keys() {
  log "generating ECDSA SSH key"
  mkdir -p "$CERTS_DIR"
  rm -f "$EC_PRIVATE_KEY" "$EC_PUBLIC_KEY" "$EC_PUBLIC_KEY_PEM"
  ssh-keygen -t ecdsa -b 384 -N "" -f "$EC_PRIVATE_KEY" -C ""
  chmod 600 "$EC_PRIVATE_KEY"
  
  log "converting public key to PEM format"
  ssh-keygen -e -m PEM -f "$EC_PUBLIC_KEY" > "$EC_PUBLIC_KEY_PEM"
  
  log "ECDSA keys generated successfully"
}

check_ec_keys() {
  if [ -f "$EC_PRIVATE_KEY" ] && [ -f "$EC_PUBLIC_KEY" ] && [ -f "$EC_PUBLIC_KEY_PEM" ]; then
    log "EC keys already exist"
    return 0
  fi
  return 1
}

if [ "${BASH_SOURCE[0]}" = "${0}" ]; then
  if check_ec_keys; then
    log "EC keys already present, skipping generation"
  else
    generate_ec_keys
  fi
fi
