#!/usr/bin/env bash
set -e

SCRIPT_NAME="ec-keys"

CERTS_DIR="${CERTS_DIR:-/app/certs}"
EC_PRIVATE_KEY="${CERTS_DIR}/ec_private.key"
EC_PUBLIC_KEY="${CERTS_DIR}/ec_private.key.pub"
EC_PRIVATE_KEY_PKCS8="${CERTS_DIR}/ec_private.key.pkcs8.pem"

log() { echo "[$SCRIPT_NAME] $*"; }
die() { echo "[$SCRIPT_NAME] ERROR: $*" >&2; exit 1; }

generate_ec_keys() {
  log "generating ECDSA key pair in OpenSSH format"
  mkdir -p "$CERTS_DIR"
  rm -f "$EC_PRIVATE_KEY" "$EC_PUBLIC_KEY" "$EC_PUBLIC_KEY.pem" "$EC_PRIVATE_KEY_PKCS8"

  ssh-keygen -t ecdsa -b 384 -N "" -f "$EC_PRIVATE_KEY" -C ""
  ssh-keygen -f "$EC_PUBLIC_KEY" -e -m pkcs8 > "$EC_PUBLIC_KEY.pem"

  cp "$EC_PRIVATE_KEY" /tmp/ec_temp_key
  chmod 600 /tmp/ec_temp_key
  ssh-keygen -p -N "" -m pem -f /tmp/ec_temp_key -q
  openssl pkcs8 -topk8 -nocrypt -in /tmp/ec_temp_key -out "$EC_PRIVATE_KEY_PKCS8"
  rm -f /tmp/ec_temp_key

  chmod 600 "$EC_PRIVATE_KEY" "$EC_PRIVATE_KEY_PKCS8"
  chmod 644 "$EC_PUBLIC_KEY" "$EC_PUBLIC_KEY.pem"
  log "ECDSA keys generated successfully"
}

check_ec_keys() {
  [ -f "$EC_PRIVATE_KEY" ] && [ -f "$EC_PUBLIC_KEY" ] && [ -f "$EC_PRIVATE_KEY_PKCS8" ]
}

check_ec_keys && {
  log "EC keys already exist, skipping"
  exit 0
}

generate_ec_keys
