#!/bin/sh
set -e

echo "[entrypoint] starting Flower node initialization"

CERTS_DIR="${CERTS_DIR:-/app/certs}"

# Step 1: Run bootstrap to get certificates
echo "[entrypoint] running bootstrap..."
/usr/local/bin/bootstrap.sh

# Step 2: Download and install FAB
echo "[entrypoint] downloading and installing FAB..."
/usr/local/bin/download-fab.sh

# Step 3: Copy certificates to Flower's default location
FLWR_CERTS_DIR="${HOME}/.flwr/certificates"
mkdir -p "$FLWR_CERTS_DIR"
cp "${CERTS_DIR}/mentishub-root-ca.crt" "$FLWR_CERTS_DIR/ca.crt"
cp "${CERTS_DIR}/node.crt" "$FLWR_CERTS_DIR/client.crt"
cp "${CERTS_DIR}/node.key" "$FLWR_CERTS_DIR/client.key"
echo "[entrypoint] certificates copied to Flower directory"

# Step 4: Start certificate renewal in background
if [ "${ENABLE_CERT_RENEWAL:-true}" = "true" ]; then
  echo "[entrypoint] starting certificate renewal process in background"
  export CERTS_DIR
  /usr/local/bin/renew-certs.sh &
fi

echo "[entrypoint] initialization complete, starting Flower service: $@"
exec "$@"
