#!/usr/bin/env bash
set -e

SCRIPT_NAME="ec-keys"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

CERTS_DIR="${CERTS_DIR:-/app/certs}"
EC_PRIVATE_KEY="${CERTS_DIR}/ec_private.key"
EC_PUBLIC_KEY="${CERTS_DIR}/ec_private.key.pub"

log() { echo "[$SCRIPT_NAME] $*"; }
die() { echo "[$SCRIPT_NAME] ERROR: $*" >&2; exit 1; }

generate_ec_keys() {
  log "generating ECDSA key pair in OpenSSH format"
  mkdir -p "$CERTS_DIR"
  rm -f "$EC_PRIVATE_KEY" "$EC_PUBLIC_KEY" "$EC_PUBLIC_KEY.pem"
  
  # Generate SSH key pair
  ssh-keygen -t ecdsa -b 384 -N "" -f "$EC_PRIVATE_KEY" -C ""
  
  # Also generate PEM format public key for registration with Flower
  # Convert SSH public key to PEM format
  ssh-keygen -f "$EC_PUBLIC_KEY" -e -m pkcs8 > "$EC_PUBLIC_KEY.pem"
  
  chmod 600 "$EC_PRIVATE_KEY"
  chmod 644 "$EC_PUBLIC_KEY" "$EC_PUBLIC_KEY.pem"
  log "ECDSA keys generated successfully"
}

check_ec_keys() {
  [ -f "$EC_PRIVATE_KEY" ] && [ -f "$EC_PUBLIC_KEY" ]
}

check_ec_keys && {
  log "EC keys already exist, skipping"
  exit 0
}

generate_ec_keys
