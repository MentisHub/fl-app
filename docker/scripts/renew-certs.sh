#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(dirname "$0")"
. "${SCRIPT_DIR}/bootstrap.sh"

LOCK_FILE="${CERTS_DIR}/.renew.lock"
RENEW_THRESHOLD_DAYS=${RENEW_THRESHOLD_DAYS:-7}
CERT_CHECK_INTERVAL_HOURS=${CERT_CHECK_INTERVAL_HOURS:-24}
MAX_RETRIES=3
RETRY_DELAY=10

log() { echo "[cert-renew] $*"; }
log_error() { echo "[cert-renew] ERROR: $*" >&2; }

renew_certificate() {
  log "certificate expiring soon, attempting renewal"

  if [ ! -f "$CERT_FILE" ] || [ ! -f "$KEY_FILE" ] || [ ! -f "$CA_FILE" ]; then
    log_error "current certificates not found, cannot renew"
    return 1
  fi

  exec 9>"$LOCK_FILE"
  if ! flock -n 9; then
    log "another renewal process is already running, skipping"
    return 0
  fi

  CN=$(openssl x509 -in "$CERT_FILE" -noout -subject | sed 's/.*CN=\([^,]*\).*/\1/')
  log "renewing certificate for CN=$CN"

  TMP_KEY="${KEY_FILE}.new"

  openssl genrsa -out "$TMP_KEY" 2048
  chmod 600 "$TMP_KEY"

  openssl req -new -key "$TMP_KEY" -out "$CSR_FILE" \
    -subj "/C=BR/O=MentisHub/CN=$CN"

  CSR_PEM=$(cat "$CSR_FILE")

  ATTEMPT=1
  while [ "$ATTEMPT" -le "$MAX_RETRIES" ]; do
    log "renew attempt $ATTEMPT/$MAX_RETRIES"

    if request_certificate "$CSR_PEM" "/nodes/renew-certificate"; then
      mv "${CERT_FILE}.new" "$CERT_FILE"
      mv "$TMP_KEY" "$KEY_FILE"
      mv "${CA_FILE}.new" "$CA_FILE"
      rm -f "$CSR_FILE"
      log "certificate renewed successfully"
      return 0
    fi

    ATTEMPT=$((ATTEMPT + 1))
    if [ "$ATTEMPT" -le "$MAX_RETRIES" ]; then
      log "retrying in ${RETRY_DELAY}s..."
      sleep "$RETRY_DELAY"
    fi
  done

  log_error "certificate renewal failed after $MAX_RETRIES attempts"
  rm -f "$TMP_KEY" "$CSR_FILE"
  return 1
}

check_and_renew() {
  if [ ! -f "$CERT_FILE" ]; then
    log "no certificate found, skipping renewal check"
    return 0
  fi

  THRESHOLD_SECONDS=$((RENEW_THRESHOLD_DAYS * 86400))

  if ! openssl x509 -in "$CERT_FILE" -noout -checkend "$THRESHOLD_SECONDS" >/dev/null 2>&1; then
    log "certificate expiring within $RENEW_THRESHOLD_DAYS days"
    renew_certificate
  else
    EXPIRY_DATE=$(openssl x509 -in "$CERT_FILE" -noout -enddate | cut -d= -f2)
    log "certificate still valid (expires: $EXPIRY_DATE), no renewal needed"
  fi
}

log "starting certificate renewal monitoring (checking every ${CERT_CHECK_INTERVAL_HOURS}h)"

while true; do
  check_and_renew
  log "next check in ${CERT_CHECK_INTERVAL_HOURS} hours"
  sleep $((CERT_CHECK_INTERVAL_HOURS * 3600))
done
