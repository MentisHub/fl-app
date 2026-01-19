#!/bin/sh
set -e

BACKEND_URL="${BACKEND_URL:-https://platform-backend:3000}"
CERTS_DIR="${CERTS_DIR:-/app/certs}"
FAB_INSTALL_DIR="${FAB_INSTALL_DIR:-/app/.flwr/apps}"

CERT_FILE="${CERTS_DIR}/node.crt"
KEY_FILE="${CERTS_DIR}/node.key"
CA_FILE="${CERTS_DIR}/ca.crt"

log() {
  echo "[superexec-init] $*"
}

log_error() {
  echo "[superexec-init] ERROR: $*" >&2
}

# Wait for certificates to be available (they come from bootstrap)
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

  log "ERROR: certificates not found after ${MAX_WAIT}s"
  return 1
}

# Download FAB from backend using mTLS
download_fab() {
  log "downloading FAB from ${BACKEND_URL}"
  log "using certificates: cert=$CERT_FILE, key=$KEY_FILE, ca=$CA_FILE"
  
  # Debug: Show certificate info
  if [ -f "$CERT_FILE" ]; then
    log "Certificate details:"
    openssl x509 -in "$CERT_FILE" -noout -subject -serial -dates 2>&1 | while read line; do
      log "  $line"
    done
  else
    log_error "Certificate file not found: $CERT_FILE"
  fi

  TMP_RESPONSE=$(mktemp)
  TMP_STDERR=$(mktemp)
  
  # Make request to backend - backend extracts node info from certificate
  HTTP_STATUS=$(curl -k -sS \
    -w "%{http_code}" \
    -o "$TMP_RESPONSE" \
    --cert "$CERT_FILE" \
    --key "$KEY_FILE" \
    --cacert "$CA_FILE" \
    -X GET "${BACKEND_URL}/fabs/node/package" \
    --max-time 30 2>"$TMP_STDERR")
  
  CURL_EXIT=$?
  
  if [ $CURL_EXIT -ne 0 ]; then
    log_error "curl failed with exit code $CURL_EXIT"
    cat "$TMP_STDERR" >&2
    rm -f "$TMP_RESPONSE" "$TMP_STDERR"
    return 1
  fi

  if [ "$HTTP_STATUS" -ne 200 ]; then
    log_error "failed to download FAB (HTTP $HTTP_STATUS)"
    cat "$TMP_RESPONSE" >&2
    rm -f "$TMP_RESPONSE" "$TMP_STDERR"
    return 1
  fi
  
  rm -f "$TMP_STDERR"

  # Parse response JSON
  FAB_HASH=$(jq -r '.fabHash' "$TMP_RESPONSE")
  FAB_VERSION=$(jq -r '.version' "$TMP_RESPONSE")
  FAB_PUBLISHER=$(jq -r '.publisher' "$TMP_RESPONSE")
  FAB_NAME=$(jq -r '.name' "$TMP_RESPONSE")
  FAB_CONTENT_B64=$(jq -r '.content' "$TMP_RESPONSE")

  if [ -z "$FAB_HASH" ] || [ "$FAB_HASH" = "null" ]; then
    log "ERROR: no FAB hash in response"
    rm -f "$TMP_RESPONSE"
    return 1
  fi

  log "FAB info: ${FAB_PUBLISHER}.${FAB_NAME}.${FAB_VERSION}.${FAB_HASH}"

  # Create FAB directory (same structure as Flower uses)
  FAB_DIR="${FAB_INSTALL_DIR}/${FAB_PUBLISHER}.${FAB_NAME}.${FAB_VERSION}.${FAB_HASH}"
  mkdir -p "$FAB_DIR"

  # Decode and extract FAB content
  echo "$FAB_CONTENT_B64" | base64 -d > "${FAB_DIR}.fab"
  
  log "extracting FAB to ${FAB_DIR}"
  cd "$FAB_DIR"
  unzip -o -q "${FAB_DIR}.fab"
  rm -f "${FAB_DIR}.fab"

  log "FAB downloaded and extracted successfully"
  
  rm -f "$TMP_RESPONSE"
  
  # Store FAB_DIR in global variable (no output to avoid capture issues)
  GLOBAL_FAB_DIR="$FAB_DIR"
}

# Install FAB dependencies
install_dependencies() {
  local FAB_DIR="$1"
  
  log "checking for dependencies in: ${FAB_DIR}"
  
  if [ ! -f "${FAB_DIR}/pyproject.toml" ]; then
    log "WARN: no pyproject.toml found at ${FAB_DIR}/pyproject.toml, skipping dependency installation"
    log "Directory contents:"
    ls -la "${FAB_DIR}" 2>&1 | while read line; do log "  $line"; done
    return 0
  fi
  
  log "installing FAB dependencies from ${FAB_DIR}/pyproject.toml"
  
  # Extract dependencies from pyproject.toml and install them
  # Skip only flwr (core) as it's already in base image, but keep flwr-datasets
  DEPS=$(python3 -c "
import tomllib
with open('${FAB_DIR}/pyproject.toml', 'rb') as f:
    data = tomllib.load(f)
    deps = data.get('project', {}).get('dependencies', [])
    # Filter out only 'flwr' package (not flwr-datasets), and remove spaces before version specs
    deps = [d.replace(' (', '(') for d in deps if not d.split('(')[0].strip() == 'flwr']
    print(' '.join(deps))
")
  
  if [ -z "$DEPS" ]; then
    log "no additional dependencies to install"
    return 0
  fi
  
  log "installing: $DEPS"
  
  # Use PyTorch index for torch/torchvision packages
  if pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu $DEPS ; then
    log "FAB dependencies installed successfully"
  else
    log "ERROR: failed to install FAB dependencies"
    return 1
  fi
  
  return 0
}

# Main
log "starting FAB download and installation"

wait_for_certificates || exit 1

# Download FAB and get directory via global variable
download_fab || exit 1

# Install dependencies if pyproject.toml exists
if [ -f "${GLOBAL_FAB_DIR}/pyproject.toml" ]; then
  install_dependencies "$GLOBAL_FAB_DIR" || exit 1
else
  log "Skipping dependency installation (no pyproject.toml)"
fi

log "FAB download and installation completed"
