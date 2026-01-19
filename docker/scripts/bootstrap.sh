#!/bin/sh
set -e

echo "[entrypoint] running supernode bootstrap (SSH ECDSA)"

CERTS_DIR="${CERTS_DIR:-/app/certs}"
BACKEND_URL="${BACKEND_URL:-https://platform-backend:3000}"

CERT_FILE="${CERTS_DIR}/node.crt"
KEY_FILE="${CERTS_DIR}/node.key"
CA_FILE="${CERTS_DIR}/ca.crt"
CSR_FILE="${CERTS_DIR}/node.csr"

EC_PRIVATE_KEY="${CERTS_DIR}/ec_private.key"
EC_PUBLIC_KEY="${CERTS_DIR}/ec_private.key.pub"

mkdir -p "$CERTS_DIR"

generate_ec_keys() {
  echo "[entrypoint] generating ECDSA SSH key"

  rm -f "$EC_PRIVATE_KEY" "$EC_PUBLIC_KEY"

  ssh-keygen \
    -t ecdsa \
    -b 384 \
    -N "" \
    -f "$EC_PRIVATE_KEY" \
    -C ""

  chmod 600 "$EC_PRIVATE_KEY"
}

if [ ! -f "$CERT_FILE" ] || [ ! -f "$KEY_FILE" ] || [ ! -f "$CA_FILE" ]; then
  if [ -z "${NODE_PSK:-}" ]; then
    echo "ERROR: NODE_PSK not set"
    exit 1
  fi

  ORG_ID="$(echo "$NODE_PSK" | cut -d'.' -f1)"
  PSK_SECRET="$(echo "$NODE_PSK" | cut -d'.' -f2)"

  if [ -z "$ORG_ID" ] || [ -z "$PSK_SECRET" ]; then
    echo "ERROR: invalid NODE_PSK format"
    exit 1
  fi

  NODE_PREFIX="$(echo -n "$PSK_SECRET" | sha256sum | cut -c1-12)"
  CN="${NODE_PREFIX}.${ORG_ID}.nodes.local"

  echo "[entrypoint] generating RSA key pair"
  openssl genrsa -out "$KEY_FILE" 2048
  chmod 600 "$KEY_FILE"

  openssl req -new -key "$KEY_FILE" -out "$CSR_FILE" \
    -subj "/C=BR/O=MentisHub/CN=$CN"

  generate_ec_keys

  echo "[entrypoint] requesting certificate from $BACKEND_URL"

  HTTP_RESPONSE="$(mktemp)"

  PAYLOAD="$(jq -n \
    --arg psk "$NODE_PSK" \
    --arg csr "$(cat "$CSR_FILE")" \
    --arg ec_public_key "$(cat "$EC_PUBLIC_KEY")" \
    '{psk: $psk, csr: $csr, ec_public_key: $ec_public_key}')"

  HTTP_STATUS="$(curl -k -sS \
    -w "%{http_code}" \
    -o "$HTTP_RESPONSE" \
    -X POST "${BACKEND_URL}/nodes/bootstrap" \
    -H "Content-Type: application/json" \
    -d "$PAYLOAD" \
    --max-time 30)"

  if [ "$HTTP_STATUS" -ne 200 ] && [ "$HTTP_STATUS" -ne 201 ]; then
    echo "ERROR: bootstrap request failed (HTTP $HTTP_STATUS)"
    cat "$HTTP_RESPONSE"
    exit 1
  fi

  jq -r '.certificate' "$HTTP_RESPONSE" > "$CERT_FILE"
  jq -r '.issuing_ca' "$HTTP_RESPONSE" > "$CA_FILE"
  jq -r '.ca_chain[]' "$HTTP_RESPONSE" > "${CERTS_DIR}/ca-chain.crt"
  jq -r '.mentishub_root_ca' "$HTTP_RESPONSE" > "${CERTS_DIR}/mentishub-root-ca.crt"

  rm -f "$CSR_FILE" "$HTTP_RESPONSE"

  echo "[entrypoint] bootstrap completed successfully"
else
  echo "[entrypoint] certificates already present, skipping bootstrap"

  if [ ! -f "$EC_PRIVATE_KEY" ]; then
    generate_ec_keys
  else
    echo "[entrypoint] SSH EC key already present"
  fi
fi

echo "[bootstrap] bootstrap completed"
