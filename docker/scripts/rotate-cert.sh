#!/usr/bin/env bash
set -e

SCRIPT_NAME="rotate-cert"
source "$(dirname "$0")/common.sh"

EC_PRIVATE_KEY="$CERTS_DIR/ec_private.key"
NAMESPACE="mentishub"

[ -f "$NODE_ID_FILE" ] || die "node ID not found — has the node been activated?"
[ -f "$EC_PRIVATE_KEY" ] || die "EC private key not found"

NODE_ID=$(cat "$NODE_ID_FILE")
CHALLENGE="$NODE_ID:$(date +%s):$(head -c 16 /dev/urandom | xxd -p)"

log "creating signature..."
printf '%s' "$CHALLENGE" > /tmp/challenge.txt
ssh-keygen -Y sign -f "$EC_PRIVATE_KEY" -n "$NAMESPACE" < /tmp/challenge.txt > /tmp/signature.txt
SIGNATURE=$(cat /tmp/signature.txt | base64 -w 0 2>/dev/null || cat /tmp/signature.txt | base64)
rm -f /tmp/challenge.txt /tmp/signature.txt

log "rotating certificate..."
response=$(api_call POST "/nodes/rotate" \
  "{\"nodeId\":\"$NODE_ID\",\"challenge\":\"$CHALLENGE\",\"signature\":\"$SIGNATURE\"}") \
  || die "certificate rotation failed"

CLIENT_CERT=$(echo "$response" | jq -r '.clientCert')
ROOT_CA=$(echo "$response" | jq -r '.rootCa')

[ -n "$CLIENT_CERT" ] && [ "$CLIENT_CERT" != "null" ] || die "missing clientCert in response"

save_cert "$CLIENT_CERT"

if [ -n "$ROOT_CA" ] && [ "$ROOT_CA" != "null" ]; then
  printf '%s\n' "$ROOT_CA" > "/home/app/.flwr/certificates/ca.crt"
fi

log "certificate rotated successfully"
