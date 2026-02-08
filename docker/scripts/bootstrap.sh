#!/usr/bin/env bash
set -e

SCRIPT_NAME="bootstrap"
source "$(dirname "$0")/common.sh"

EC_PUBLIC_KEY_FILE="$CERTS_DIR/ec_private.key.pub"
EC_PUBLIC_KEY_PEM_FILE="$CERTS_DIR/ec_private.key.pub.pem"
CA_FILE="/home/app/.flwr/certificates/ca.crt"

[ -f "$REFRESH_TOKEN_FILE" ] && [ -f "$CA_FILE" ] && { log "already activated"; exit 0; }
[ -z "${NODE_PSK:-}" ] && die "NODE_PSK not set"
[ -f "$EC_PUBLIC_KEY_PEM_FILE" ] || die "EC public key PEM not found"

NODE_ID="${NODE_PSK%%.*}"
echo "$NODE_ID" > "$NODE_ID_FILE"

# Read PEM public key and encode as base64 (single line)
EC_PUBLIC_KEY=$(cat "$EC_PUBLIC_KEY_PEM_FILE" | base64 -w 0 2>/dev/null || cat "$EC_PUBLIC_KEY_PEM_FILE" | base64)

log "activating..."
response=$(api_call POST "/nodes/activate" "{\"psk\":\"$NODE_PSK\",\"ecPublicKey\":\"$EC_PUBLIC_KEY\"}") || die "activation failed"

ACCESS_TOKEN=$(echo "$response" | jq -r '.accessToken')
REFRESH_TOKEN=$(echo "$response" | jq -r '.refreshToken')
ROOT_CA=$(echo "$response" | jq -r '.rootCa')

[ -n "$ACCESS_TOKEN" ] && [ "$ACCESS_TOKEN" != "null" ] || die "missing accessToken"
[ -n "$REFRESH_TOKEN" ] && [ "$REFRESH_TOKEN" != "null" ] || die "missing refreshToken"
[ -n "$ROOT_CA" ] && [ "$ROOT_CA" != "null" ] || die "missing rootCa"

save_tokens "$ACCESS_TOKEN" "$REFRESH_TOKEN"

CA_DIR="/home/app/.flwr/certificates"
mkdir -p "$CA_DIR"
echo "$ROOT_CA" > "$CA_DIR/ca.crt"
chmod 644 "$CA_DIR/ca.crt"

log "activated successfully"
