#!/usr/bin/env bash

CERTS_DIR="${CERTS_DIR:-/app/certs}"
BACKEND_URL="${BACKEND_URL:-http://platform-backend:3000/v1}"

CLIENT_CERT_FILE="$CERTS_DIR/node.crt"
EC_PRIVATE_KEY_PKCS8="$CERTS_DIR/ec_private.key.pkcs8.pem"
NODE_ID_FILE="$CERTS_DIR/node.id"
CA_FILE="$CERTS_DIR/ca.crt"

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

  local curl_args=(-s -w "%{http_code}" -X "$method")

  # Activation PSK and rotation signatures travel in the request body, so the
  # TLS trust anchor must already be provisioned before the request is sent.
  # A CA returned by the backend is never accepted as the initial root.
  local backend_scheme="${BACKEND_URL%%://*}"
  if [ "${backend_scheme,,}" = "https" ]; then
    if [ ! -f "$CA_FILE" ] || [ ! -s "$CA_FILE" ] || [ ! -r "$CA_FILE" ]; then
      echo "[$SCRIPT_NAME] ERROR: backend TLS trust anchor missing or unusable; refusing to send credentials" >&2
      return 1
    fi
    curl_args+=(--cacert "$CA_FILE")
  fi

  local response
  response=$(mktemp)
  curl_args+=(-o "$response")

  [ -n "$data" ] && curl_args+=(-H "Content-Type: application/json" -d "$data")

  local status curl_exit=0
  status=$(curl "${curl_args[@]}" "$BACKEND_URL$endpoint" --max-time 30) || curl_exit=$?

  if [ "$curl_exit" -ne 0 ]; then
    rm -f "$response"
    echo "[$SCRIPT_NAME] ERROR: backend request failed before completion" >&2
    return 1
  fi

  if [ "$status" = "200" ] || [ "$status" = "201" ]; then
    cat "$response"
    rm -f "$response"
    return 0
  fi

  echo "[$SCRIPT_NAME] ERROR: backend request rejected with HTTP status $status" >&2
  rm -f "$response"
  return 1
}
