#!/usr/bin/env bash

CERTS_DIR="${CERTS_DIR:-/app/certs}"
BACKEND_URL="${BACKEND_URL:-http://platform-backend:3000}"
ACCESS_TOKEN_FILE="$CERTS_DIR/node.token"
REFRESH_TOKEN_FILE="$CERTS_DIR/node.refresh"
NODE_ID_FILE="$CERTS_DIR/node.id"

log() { echo "[$SCRIPT_NAME] $*"; }
die() { echo "[$SCRIPT_NAME] ERROR: $*" >&2; exit 1; }

get_access_token() {
  [ -f "$ACCESS_TOKEN_FILE" ] || return 1
  cat "$ACCESS_TOKEN_FILE"
}

get_refresh_token() {
  [ -f "$REFRESH_TOKEN_FILE" ] || return 1
  cat "$REFRESH_TOKEN_FILE"
}

save_tokens() {
  local access="$1"
  local refresh="$2"
  
  mkdir -p "$CERTS_DIR"
  echo "$access" > "$ACCESS_TOKEN_FILE"
  echo "$refresh" > "$REFRESH_TOKEN_FILE"
}

api_call() {
  local method="$1"
  local endpoint="$2"
  local data="${3:-}"
  local auth_header="${4:-}"
  
  local response
  response=$(mktemp)
  
  local curl_args=(-k -sS -w "%{http_code}" -o "$response" -X "$method")
  
  [ -n "$auth_header" ] && curl_args+=(-H "Authorization: $auth_header")
  [ -n "$data" ] && curl_args+=(-H "Content-Type: application/json" -d "$data")
  
  local status
  status=$(curl "${curl_args[@]}" "$BACKEND_URL$endpoint" --max-time 30)
  
  if [ "$status" = "200" ] || [ "$status" = "201" ]; then
    cat "$response"
    rm -f "$response"
    return 0
  fi
  
  cat "$response" >&2
  rm -f "$response"
  return 1
}
