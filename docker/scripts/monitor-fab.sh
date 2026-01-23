#!/usr/bin/env bash
set -e

. "$(dirname "$0")/download-fab.sh"

FAB_CHECK_INTERVAL_SECONDS="${FAB_CHECK_INTERVAL_SECONDS:-60}"
CURRENT_FAB_FILE="/tmp/current_fab_info"

log() { echo "[fab-monitor] $*"; }
log_error() { echo "[fab-monitor] ERROR: $*" >&2; }

download_and_install_fab() {
  local FAB_HASH="$1"
  local FAB_VERSION="$2"
  local FAB_PUBLISHER="$3"
  local FAB_NAME="$4"
  local FED_NAME="$5"

  FAB_DIR="${FAB_INSTALL_DIR}/${FAB_PUBLISHER}.${FAB_NAME}.${FAB_VERSION}.${FAB_HASH}"

  if [ -d "$FAB_DIR" ]; then
    log "FAB ${FAB_PUBLISHER}.${FAB_NAME}.${FAB_VERSION}.${FAB_HASH} already installed, skipping"
    return 0
  fi

  log "downloading new FAB: ${FAB_PUBLISHER}.${FAB_NAME}.${FAB_VERSION}.${FAB_HASH}"

  RESPONSE=$(download_fab_package "/fabs/node/package") || return 1

  FAB_CONTENT_B64=$(echo "$RESPONSE" | jq -r '.content')

  extract_fab "$FAB_CONTENT_B64" "$FAB_DIR" "$FED_NAME" || return 1
  install_dependencies "$FAB_DIR" || return 1

  log "FAB downloaded and extracted successfully"
}

check_and_install_fab() {
  FAB_INFO=$(download_fab_package "/fabs/node/info" 2>/dev/null)

  if [ $? -ne 0 ] || [ -z "$FAB_INFO" ]; then
    return 0
  fi

  FAB_HASH=$(echo "$FAB_INFO" | jq -r '.fabHash')
  FAB_VERSION=$(echo "$FAB_INFO" | jq -r '.version')
  FAB_PUBLISHER=$(echo "$FAB_INFO" | jq -r '.publisher')
  FAB_NAME=$(echo "$FAB_INFO" | jq -r '.name')
  FED_NAME=$(echo "$FAB_INFO" | jq -r '.federationName')
  SL_ADDR=$(echo "$FAB_INFO" | jq -r '.superlinkAddress // "superlink:9093"')

  if [ -z "$FAB_HASH" ] || [ "$FAB_HASH" = "null" ]; then
    return 0
  fi

  if [ -f "$CURRENT_FAB_FILE" ]; then
    LAST_FAB_HASH=$(cat "$CURRENT_FAB_FILE")
  else
    LAST_FAB_HASH=""
  fi

  if [ "$FAB_HASH" != "$LAST_FAB_HASH" ]; then
    log "detected new FAB: ${FAB_PUBLISHER}.${FAB_NAME}.${FAB_VERSION}.${FAB_HASH}"

    if download_and_install_fab "$FAB_HASH" "$FAB_VERSION" "$FAB_PUBLISHER" "$FAB_NAME" "$FED_NAME" "$SL_ADDR"; then
      echo "$FAB_HASH" > "$CURRENT_FAB_FILE"
      log "FAB update completed successfully"
    else
      log_error "failed to download/install FAB"
      return 1
    fi
  else
    log "current FAB (${FAB_HASH}) already installed, no update needed"
  fi
}

log "starting FAB monitoring (checking every ${FAB_CHECK_INTERVAL_SECONDS}s)"

while true; do
  check_and_install_fab
  log "next check in ${FAB_CHECK_INTERVAL_SECONDS}s"
  sleep "$FAB_CHECK_INTERVAL_SECONDS"
done
