#!/usr/bin/env bash
set -e

SCRIPT_NAME="node-sync"
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/download-fab.sh"

SYNC_INTERVAL="${SYNC_INTERVAL_SECONDS:-60}"
CURRENT_FAB_FILE="/tmp/current_fab_info"
CURRENT_RUN_FILE="/tmp/current_run_id"

refresh_if_expired() {
  local access_token
  access_token=$(get_access_token) || return 1
  
  local refresh_token
  refresh_token=$(get_refresh_token) || return 1
  
  log "refreshing tokens..."
  local response
  response=$(api_call POST "/nodes/refresh" "{\"refreshToken\":\"$refresh_token\"}") || return 1
  
  local new_access
  new_access=$(echo "$response" | jq -r '.accessToken')
  local new_refresh
  new_refresh=$(echo "$response" | jq -r '.refreshToken')
  
  [ -n "$new_access" ] && [ "$new_access" != "null" ] || return 1
  [ -n "$new_refresh" ] && [ "$new_refresh" != "null" ] || return 1
  
  save_tokens "$new_access" "$new_refresh"
  log "tokens refreshed"
}

perform_heartbeat() {
  local access_token
  access_token=$(get_access_token) || return 1
  
  local response
  if ! response=$(api_call POST "/nodes/heartbeat" "" "Node $access_token"); then
    log "heartbeat failed, attempting token refresh..."
    if refresh_if_expired; then
      access_token=$(get_access_token)
      response=$(api_call POST "/nodes/heartbeat" "" "Node $access_token") || return 1
    else
      log "token refresh failed"
      return 1
    fi
  fi
  
  echo "$response"
}

handle_training_update() {
  local response="$1"
  
  if ! echo "$response" | jq -e '.training' >/dev/null 2>&1; then
    log "no active training"
    return 0
  fi
  
  local fab_name run_id
  fab_name=$(echo "$response" | jq -r '.training.fabName')
  run_id=$(echo "$response" | jq -r '.training.runId')
  
  log "active training: runId=$run_id, fab=$fab_name"
  
  local fab_hash
  fab_hash=$(echo "${fab_name%.fab}" | cut -d'.' -f4)
  
  local last_fab_hash=""
  [ -f "$CURRENT_FAB_FILE" ] && last_fab_hash=$(cat "$CURRENT_FAB_FILE")
  
  local last_run_id=""
  [ -f "$CURRENT_RUN_FILE" ] && last_run_id=$(cat "$CURRENT_RUN_FILE")
  
  if [ "$fab_hash" != "$last_fab_hash" ]; then
    log "new FAB detected: $fab_name"
    download_and_install_initial_fab && {
      echo "$fab_hash" > "$CURRENT_FAB_FILE"
      echo "$run_id" > "$CURRENT_RUN_FILE"
      log "FAB installed"
    }
  elif [ "$run_id" != "$last_run_id" ]; then
    log "training changed: updating config"
    echo "$run_id" > "$CURRENT_RUN_FILE"
  fi
}

log "starting sync (interval: ${SYNC_INTERVAL}s)"

while true; do
  if response=$(perform_heartbeat 2>&1); then
    handle_training_update "$response"
  else
    log "sync failed"
  fi
  
  sleep "$SYNC_INTERVAL"
done
