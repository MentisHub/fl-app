#!/usr/bin/env bash

CERTS_DIR="${CERTS_DIR:-/app/certs}"
BACKEND_URL="${BACKEND_URL:-http://platform-backend:3000/v1}"

CLIENT_CERT_FILE="$CERTS_DIR/node.crt"
EC_PRIVATE_KEY_PKCS8="$CERTS_DIR/ec_private.key.pkcs8.pem"
NODE_ID_FILE="$CERTS_DIR/node.id"

log() { echo "[$SCRIPT_NAME] $*"; }
die() { echo "[$SCRIPT_NAME] ERROR: $*" >&2; exit 1; }

get_client_cert() {
  [ -f "$CLIENT_CERT_FILE" ] || return 1
  cat "$CLIENT_CERT_FILE"
}

save_cert() {
  local cert="$1"
  mkdir -p "$CERTS_DIR"
  printf '%s\n' "$cert" > "$CLIENT_CERT_FILE"
  chmod 644 "$CLIENT_CERT_FILE"
}

api_call() {
  local method="$1"
  local endpoint="$2"
  local data="${3:-}"

  local response
  response=$(mktemp)

  local curl_args=(-k -sS -w "%{http_code}" -o "$response" -X "$method")

  [ -n "$data" ] && curl_args+=(-H "Content-Type: application/json" -d "$data")

  local status
  status=$(curl "${curl_args[@]}" "$BACKEND_URL$endpoint" --max-time 30)

  if [ "$status" = "200" ] || [ "$status" = "201" ]; then
    cat "$response"
    rm -f "$response"
    return 0
  fi

  cat "$response" >&2
  rm -f "$response"
  return 1
}
