#!/usr/bin/env bash
set -e

SCRIPT_NAME="recover"
source "$(dirname "$0")/common.sh"

EC_PRIVATE_KEY="$CERTS_DIR/ec_private.key"
NAMESPACE="mentishub"

[ -f "$NODE_ID_FILE" ] || die "node ID not found"
[ -f "$EC_PRIVATE_KEY" ] || die "EC private key not found"

NODE_ID=$(cat "$NODE_ID_FILE")
CHALLENGE="$NODE_ID:$(date +%s):$(head -c 16 /dev/urandom | xxd -p)"

log "creating signature..."
echo -n "$CHALLENGE" > /tmp/challenge.txt
ssh-keygen -Y sign -f "$EC_PRIVATE_KEY" -n "$NAMESPACE" < /tmp/challenge.txt > /tmp/signature.txt
SIGNATURE=$(cat /tmp/signature.txt | base64 -w 0)
rm -f /tmp/challenge.txt /tmp/signature.txt

log "recovering credentials..."
response=$(api_call POST "/nodes/recover" "{\"nodeId\":\"$NODE_ID\",\"challenge\":\"$CHALLENGE\",\"signature\":\"$SIGNATURE\"}") || die "recovery failed"

ACCESS_TOKEN=$(echo "$response" | jq -r '.accessToken')
REFRESH_TOKEN=$(echo "$response" | jq -r '.refreshToken')

[ -n "$ACCESS_TOKEN" ] && [ "$ACCESS_TOKEN" != "null" ] || die "missing accessToken"
[ -n "$REFRESH_TOKEN" ] && [ "$REFRESH_TOKEN" != "null" ] || die "missing refreshToken"

save_tokens "$ACCESS_TOKEN" "$REFRESH_TOKEN"
log "credentials recovered successfully"
