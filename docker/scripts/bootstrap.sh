#!/bin/bash
set -e

CERTS_DIR="${CERTS_DIR:-/app/certs}"
BACKEND_URL="${BACKEND_URL:-https://platform-backend:3000}"

CERT_FILE="${CERTS_DIR}/node.crt"
KEY_FILE="${CERTS_DIR}/node.key"
CA_FILE="${CERTS_DIR}/ca.crt"
CSR_FILE="${CERTS_DIR}/node.csr"
EC_PRIVATE_KEY="${CERTS_DIR}/ec_private.key"
EC_PUBLIC_KEY="${CERTS_DIR}/ec_private.key.pub"
EC_PUBLIC_KEY_PEM="${CERTS_DIR}/ec_public.pem"

log() { echo "[bootstrap] $*"; }
log_error() { echo "[bootstrap] ERROR: $*" >&2; }

mkdir -p "$CERTS_DIR"

request_certificate() {
  local CSR="$1"
  local ENDPOINT="$2"
  local EXTRA_PAYLOAD="$3"

  HTTP_RESPONSE=$(mktemp)

  if [ -n "$EXTRA_PAYLOAD" ]; then
    PAYLOAD=$(jq -n \
      --arg csr "$CSR" \
      --argjson payload "$EXTRA_PAYLOAD" \
      '{csr: $csr} + $payload')
  else
    PAYLOAD=$(jq -n --arg csr "$CSR" '{csr: $csr}')
  fi

  CURL_OPTS="-k -sS"
  [ -f "$CERT_FILE" ] && CURL_OPTS="$CURL_OPTS --cert $CERT_FILE"
  [ -f "$KEY_FILE" ] && CURL_OPTS="$CURL_OPTS --key $KEY_FILE"
  [ -f "$CA_FILE" ] && CURL_OPTS="$CURL_OPTS --cacert $CA_FILE"

  HTTP_STATUS=$(curl $CURL_OPTS \
    -w "%{http_code}" \
    -o "$HTTP_RESPONSE" \
    -X POST "${BACKEND_URL}${ENDPOINT}" \
    -H "Content-Type: application/json" \
    -d "$PAYLOAD" \
    --max-time 30 2>&1)

  CURL_EXIT=$?

  if [ $CURL_EXIT -ne 0 ]; then
    log_error "failed to reach backend (curl exit code: $CURL_EXIT)"
    log_error "curl output: $HTTP_STATUS"
    rm -f "$HTTP_RESPONSE"
    return 1
  fi

  if [ "$HTTP_STATUS" -ne 200 ] && [ "$HTTP_STATUS" -ne 201 ]; then
    log_error "request failed (HTTP $HTTP_STATUS)"
    cat "$HTTP_RESPONSE" >&2
    rm -f "$HTTP_RESPONSE"
    return 1
  fi

  if ! jq . "$HTTP_RESPONSE" >/dev/null 2>&1; then
    log_error "backend returned invalid JSON"
    cat "$HTTP_RESPONSE" >&2
    rm -f "$HTTP_RESPONSE"
    return 1
  fi

  jq -r '.certificate' "$HTTP_RESPONSE" > "${CERT_FILE}.new"
  jq -r '.issuingCa' "$HTTP_RESPONSE" > "${CA_FILE}.new"
  jq -r '.caChain[]' "$HTTP_RESPONSE" > "${CERTS_DIR}/ca-chain.crt"
  jq -r '.rootCa' "$HTTP_RESPONSE" > "${CERTS_DIR}/mentishub-root-ca.crt"

  rm -f "$HTTP_RESPONSE"
  return 0
}

if [ "${BASH_SOURCE[0]}" = "${0}" ]; then
  if [ ! -f "$CERT_FILE" ] || [ ! -f "$KEY_FILE" ] || [ ! -f "$CA_FILE" ]; then
    if [ -z "${NODE_PSK:-}" ]; then
      log_error "NODE_PSK not set"
      exit 1
    fi

    ORG_ID=$(echo "$NODE_PSK" | cut -d'.' -f1)
    PSK_SECRET=$(echo "$NODE_PSK" | cut -d'.' -f2)

    if [ -z "$ORG_ID" ] || [ -z "$PSK_SECRET" ]; then
      log_error "invalid NODE_PSK format"
      exit 1
    fi

    NODE_PREFIX=$(echo -n "$PSK_SECRET" | sha256sum | cut -c1-12)
    CN="${NODE_PREFIX}.${ORG_ID}.nodes.local"

    log "generating RSA key pair"
    openssl genrsa -out "$KEY_FILE" 2048
    chmod 600 "$KEY_FILE"

    openssl req -new -key "$KEY_FILE" -out "$CSR_FILE" \
      -subj "/C=BR/O=MentisHub/CN=$CN"

    log "ensuring EC keys are present"
    /usr/local/bin/generate-ec-keys.sh

    if [ ! -f "$EC_PUBLIC_KEY_PEM" ]; then
      log_error "EC public key PEM file not found: $EC_PUBLIC_KEY_PEM"
      exit 1
    fi

    log "requesting certificate from backend"

    EC_PUBLIC_KEY_CONTENT=$(cat "$EC_PUBLIC_KEY_PEM" | base64 -w0)
    
    if [ -z "$EC_PUBLIC_KEY_CONTENT" ]; then
      log_error "EC public key content is empty after base64 encoding"
      exit 1
    fi

    EXTRA_PAYLOAD=$(jq -n \
      --arg psk "$NODE_PSK" \
      --arg ecPublicKey "$EC_PUBLIC_KEY_CONTENT" \
      '{payload: {psk: $psk, ecPublicKey: $ecPublicKey}}' | jq -r '.payload')

    if request_certificate "$(cat "$CSR_FILE")" "/nodes/bootstrap" "$EXTRA_PAYLOAD"; then
      mv "${CERT_FILE}.new" "$CERT_FILE"
      mv "${CA_FILE}.new" "$CA_FILE"
      rm -f "$CSR_FILE"
      log "bootstrap completed successfully"
    else
      rm -f "$CSR_FILE"
      exit 1
    fi
  else
    log "certificates already present, skipping bootstrap"
  fi
fi
