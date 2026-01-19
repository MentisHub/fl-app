#!/bin/sh
set -e

CERTS_DIR="${CERTS_DIR:-/app/certs}"
BACKEND_URL="${BACKEND_URL:-https://platform-backend:3000}"

CERT_FILE="${CERTS_DIR}/node.crt"
KEY_FILE="${CERTS_DIR}/node.key"
CA_FILE="${CERTS_DIR}/ca.crt"
LOCK_FILE="${CERTS_DIR}/.renew.lock"

RENEW_THRESHOLD_DAYS=${RENEW_THRESHOLD_DAYS:-7}
CERT_CHECK_INTERVAL_HOURS=${CERT_CHECK_INTERVAL_HOURS:-24}
MAX_RETRIES=3
RETRY_DELAY=10

log() {
  echo "[cert-renew] $*"
}

renew_certificate() {
  log "Certificate expiring soon, attempting renewal"

  if [ -z "$BACKEND_URL" ]; then
    log "ERROR: BACKEND_URL not set"
    return 1
  fi

  if [ ! -f "$CERT_FILE" ] || [ ! -f "$KEY_FILE" ] || [ ! -f "$CA_FILE" ]; then
    log "ERROR: current certificates not found, cannot renew"
    return 1
  fi

  exec 9>"$LOCK_FILE"
  if ! flock -n 9; then
    log "Another renewal process is already running, skipping"
    return 0
  fi

  CN=$(openssl x509 -in "$CERT_FILE" -noout -subject | sed 's/.*CN=\([^,]*\).*/\1/')
  log "Renewing certificate for CN=$CN"

  TMP_KEY="${KEY_FILE}.new"
  TMP_CERT="${CERT_FILE}.new"
  TMP_CA="${CA_FILE}.new"
  CSR_FILE="${CERTS_DIR}/node.csr"

  openssl genrsa -out "$TMP_KEY" 2048
  chmod 600 "$TMP_KEY"

  openssl req -new -key "$TMP_KEY" -out "$CSR_FILE" \
    -subj "/C=BR/O=MentisHub/CN=$CN"

  CSR_PEM=$(cat "$CSR_FILE")

  ATTEMPT=1
  while [ "$ATTEMPT" -le "$MAX_RETRIES" ]; do
    log "Renew attempt $ATTEMPT/$MAX_RETRIES"

    HTTP_RESPONSE=$(mktemp)

    if ! HTTP_STATUS=$(curl -k -sS \
      -w "%{http_code}" \
      -o "$HTTP_RESPONSE" \
      --cert "$CERT_FILE" \
      --key "$KEY_FILE" \
      --cacert "$CA_FILE" \
      -X POST "${BACKEND_URL}/nodes/renew-certificate" \
      -H "Content-Type: application/json" \
      -d "{\"csr\":\"${CSR_PEM}\"}" \
      --max-time 30 \
      2>/dev/null); then
      log "WARN: failed to reach backend (network/DNS)"
    elif [ "$HTTP_STATUS" -ne 200 ]; then
      log "WARN: backend returned HTTP $HTTP_STATUS"
      cat "$HTTP_RESPONSE"
    elif ! jq . "$HTTP_RESPONSE" >/dev/null 2>&1; then
      log "WARN: backend returned invalid JSON"
      cat "$HTTP_RESPONSE"
    else
      jq -r '.certificate' "$HTTP_RESPONSE" > "$TMP_CERT"
      jq -r '.issuing_ca' "$HTTP_RESPONSE" > "$TMP_CA"
      jq -r '.ca_chain[]' "$HTTP_RESPONSE" > "${CERTS_DIR}/ca-chain.crt"
      jq -r '.mentishub_root_ca' "$HTTP_RESPONSE" > "${CERTS_DIR}/mentishub-root-ca.crt"

      mv "$TMP_CERT" "$CERT_FILE"
      mv "$TMP_KEY" "$KEY_FILE"
      mv "$TMP_CA" "$CA_FILE"

      rm -f "$CSR_FILE" "$HTTP_RESPONSE"
      log "Certificate renewed successfully"
      return 0
    fi

    rm -f "$HTTP_RESPONSE"
    ATTEMPT=$((ATTEMPT + 1))
    log "Retrying in ${RETRY_DELAY}s..."
    sleep "$RETRY_DELAY"
  done

  log "ERROR: certificate renewal failed after $MAX_RETRIES attempts"
  rm -f "$TMP_KEY" "$CSR_FILE"
  return 1
}

check_and_renew() {
  if [ ! -f "$CERT_FILE" ]; then
    log "No certificate found, skipping renewal check"
    return 0
  fi

  THRESHOLD_SECONDS=$((RENEW_THRESHOLD_DAYS * 86400))
  
  if ! openssl x509 -in "$CERT_FILE" -noout -checkend "$THRESHOLD_SECONDS" >/dev/null 2>&1; then
    log "Certificate expiring within $RENEW_THRESHOLD_DAYS days"
    renew_certificate
  else
    EXPIRY_DATE=$(openssl x509 -in "$CERT_FILE" -noout -enddate | cut -d= -f2)
    log "Certificate still valid (expires: $EXPIRY_DATE), no renewal needed"
  fi
}

while true; do
  check_and_renew
  log "Next check in ${CERT_CHECK_INTERVAL_HOURS} hours"
  sleep $((CERT_CHECK_INTERVAL_HOURS * 3600))
done
