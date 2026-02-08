#!/usr/bin/env bash
set -e

SCRIPT_NAME="fab-download"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/common.sh"

FAB_INSTALL_DIR="${FAB_INSTALL_DIR:-/app/.flwr/apps}"

download_fab_package() {
  local token
  token=$(get_access_token) || die "token not found"

  api_call GET "$1" "" "Node $token" 2>/dev/null || return 1
}

extract_and_install_fab() {
  local content="$1"
  local dir="$2"
  local fed_name="$3"

  [ -z "$content" ] || [ "$content" = "null" ] && die "FAB content is null"

  mkdir -p "$dir"
  local zip="${dir}/fab.zip"

  echo "$content" | base64 -d > "$zip"
  [ -s "$zip" ] || die "failed to decode FAB content"

  unzip -q -o "$zip" -d "$dir"
  rm -f "$zip"

  [ -f "${dir}/pyproject.toml" ] || die "pyproject.toml not found"

  cat <<EOF >> "${dir}/pyproject.toml"

[tool.flwr.federations.${fed_name}]
address = "superlink:9093"
root-certificates = "ca.crt"
EOF

  log "installing dependencies"
  (cd "$dir" && pip install --no-cache-dir -e . > /dev/null 2>&1) || die "dependency installation failed"
  
  log "marking node as ready"
  local token
  token=$(get_access_token) || die "token not found"
  api_call POST "/nodes/ready" "{}" "Node $token" || log "WARNING: failed to mark node as ready"
}

download_and_install_initial_fab() {
  log "downloading initial FAB"

  local response
  response=$(download_fab_package "/fabs/node/package") || {
    log "no FAB available, waiting for assignment"
    return 0
  }

  local hash version publisher name content fed_name
  hash=$(echo "$response" | jq -r '.fabHash')
  version=$(echo "$response" | jq -r '.version')
  publisher=$(echo "$response" | jq -r '.publisherName')
  name=$(echo "$response" | jq -r '.name')
  content=$(echo "$response" | jq -r '.content')
  fed_name=$(echo "$response" | jq -r '.federationName')

  [ -z "$hash" ] || [ "$hash" = "null" ] && {
    log "no FAB available, waiting for assignment"
    return 0
  }

  [ -z "$fed_name" ] || [ "$fed_name" = "null" ] && die "federation name is null"

  log "installing ${publisher}.${name}.${version}.${hash}"

  local dir="${FAB_INSTALL_DIR}/${publisher}.${name}.${version}.${hash}"
  extract_and_install_fab "$content" "$dir" "$fed_name"

  log "FAB installed for federation: ${fed_name}"
}

if [ "${BASH_SOURCE[0]}" = "${0}" ]; then
  download_and_install_initial_fab
fi
