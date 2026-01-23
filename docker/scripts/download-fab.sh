#!/bin/bash
set -e

BACKEND_URL="${BACKEND_URL:-https://platform-backend:3000}"
CERTS_DIR="${CERTS_DIR:-/app/certs}"
FAB_INSTALL_DIR="${FAB_INSTALL_DIR:-/app/.flwr/apps}"

CERT_FILE="${CERTS_DIR}/node.crt"
KEY_FILE="${CERTS_DIR}/node.key"
CA_FILE="${CERTS_DIR}/ca.crt"

log() { echo "[fab-download] $*"; }
log_error() { echo "[fab-download] ERROR: $*" >&2; }

wait_for_certificates() {
  log "waiting for certificates..."
  MAX_WAIT=60
  WAITED=0

  while [ $WAITED -lt $MAX_WAIT ]; do
    if [ -f "$CERT_FILE" ] && [ -f "$KEY_FILE" ] && [ -f "$CA_FILE" ]; then
      log "certificates found"
      return 0
    fi
    sleep 1
    WAITED=$((WAITED + 1))
  done

  log_error "certificates not found after ${MAX_WAIT}s"
  return 1
}

download_fab_package() {
  local ENDPOINT="$1"

  TMP_RESPONSE=$(mktemp)
  TMP_STDERR=$(mktemp)

  HTTP_STATUS=$(curl -k -sS \
    -w "%{http_code}" \
    -o "$TMP_RESPONSE" \
    --cert "$CERT_FILE" \
    --key "$KEY_FILE" \
    --cacert "$CA_FILE" \
    -X GET "${BACKEND_URL}${ENDPOINT}" \
    --max-time 30 2>"$TMP_STDERR")

  CURL_EXIT=$?

  if [ $CURL_EXIT -ne 0 ]; then
    log_error "curl failed with exit code $CURL_EXIT"
    cat "$TMP_STDERR" >&2
    rm -f "$TMP_RESPONSE" "$TMP_STDERR"
    return 1
  fi

  if [ "$HTTP_STATUS" -ne 200 ]; then
    if [ "$HTTP_STATUS" -eq 404 ]; then
      log "no active training run assigned to this node"
    else
      log_error "failed to download (HTTP $HTTP_STATUS)"
      cat "$TMP_RESPONSE" >&2
    fi
    rm -f "$TMP_RESPONSE" "$TMP_STDERR"
    return 1
  fi

  rm -f "$TMP_STDERR"
  cat "$TMP_RESPONSE"
  rm -f "$TMP_RESPONSE"
  return 0
}

extract_fab() {
  local FAB_CONTENT_B64="$1"
  local FAB_DIR="$2"
  local FED_NAME="$3"

  mkdir -p "$FAB_DIR"
  echo "$FAB_CONTENT_B64" | base64 -d > "${FAB_DIR}.fab"

  log "extracting FAB to ${FAB_DIR}"
  cd "$FAB_DIR"
  unzip -o -q "${FAB_DIR}.fab"
  rm -f "${FAB_DIR}.fab"

  cat <<EOF >> pyproject.toml

[tool.flwr.federations.${FED_NAME}]
address = "superlink:9093"
root-certificates = "ca.crt"
EOF

  ln -sf "$CA_FILE" "${FAB_DIR}/ca.crt"
}

install_dependencies() {
  local FAB_DIR="$1"

  if [ ! -f "${FAB_DIR}/pyproject.toml" ]; then
    log "no pyproject.toml found, skipping dependency installation"
    return 0
  fi

  log "installing FAB dependencies from ${FAB_DIR}/pyproject.toml"

  if pip install \
    --no-cache-dir \
    --prefer-binary \
    --extra-index-url https://download.pytorch.org/whl/cpu \
    "${FAB_DIR}" 2>&1; then
    log "FAB dependencies installed successfully"
  else
    log_error "failed to install FAB dependencies"
    return 1
  fi

  return 0
}

if [ "${BASH_SOURCE[0]}" = "${0}" ]; then
  log "starting FAB download and installation"

  wait_for_certificates || exit 1

  if ! RESPONSE=$(download_fab_package "/fabs/node/package"); then
    log "no FAB available, node will wait for assignment"
    exit 0
  fi

  FAB_HASH=$(echo "$RESPONSE" | jq -r '.fabHash')
  FAB_VERSION=$(echo "$RESPONSE" | jq -r '.version')
  FAB_PUBLISHER=$(echo "$RESPONSE" | jq -r '.publisherName')
  FAB_NAME=$(echo "$RESPONSE" | jq -r '.name')
  FAB_CONTENT_B64=$(echo "$RESPONSE" | jq -r '.content')
  FED_NAME=$(echo "$RESPONSE" | jq -r '.federationName')

  if [ -z "$FAB_HASH" ] || [ "$FAB_HASH" = "null" ]; then
    log "no FAB available, node will wait for assignment"
    exit 0
  fi

  if [ -z "$FED_NAME" ] || [ "$FED_NAME" = "null" ]; then
    log_error "federation name is null or empty"
    exit 1
  fi

  log "FAB info: ${FAB_PUBLISHER}.${FAB_NAME}.${FAB_VERSION}.${FAB_HASH}"

  FAB_DIR="${FAB_INSTALL_DIR}/${FAB_PUBLISHER}.${FAB_NAME}.${FAB_VERSION}.${FAB_HASH}"

  extract_fab "$FAB_CONTENT_B64" "$FAB_DIR" "$FED_NAME" || exit 1
  install_dependencies "$FAB_DIR" || exit 1

  log "FAB download and installation completed for federation: ${FED_NAME}"
fi
