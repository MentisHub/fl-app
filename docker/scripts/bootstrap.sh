#!/usr/bin/env bash
set -e

SCRIPT_NAME="bootstrap"
source "$(dirname "$0")/common.sh"

EC_PUBLIC_KEY_PEM_FILE="$CERTS_DIR/ec_private.key.pub.pem"
CA_DIR="/home/app/.flwr/certificates"
CA_FILE="$CA_DIR/ca.crt"

[ -f "$CLIENT_CERT_FILE" ] && [ -f "$CA_FILE" ] && { log "already activated"; exit 0; }
[ -z "${NODE_PSK:-}" ] && die "NODE_PSK not set"
[ -f "$EC_PUBLIC_KEY_PEM_FILE" ] || die "EC public key PEM not found"

NODE_ID="${NODE_PSK%%.*}"
echo "$NODE_ID" > "$NODE_ID_FILE"

EC_PUBLIC_KEY=$(cat "$EC_PUBLIC_KEY_PEM_FILE" | base64 -w 0 2>/dev/null || cat "$EC_PUBLIC_KEY_PEM_FILE" | base64)

collect_metadata() {
  local cpu_cores arch ram_total_bytes ram_avail_bytes cpu_model cpu_freq_mhz
  local disk_total_bytes disk_avail_bytes os_name

  cpu_cores=$(nproc 2>/dev/null || echo "null")
  arch=$(uname -m 2>/dev/null || echo "unknown")
  ram_total_bytes=$(awk '/MemTotal/ { print $2 * 1024 }' /proc/meminfo 2>/dev/null || echo "null")
  ram_avail_bytes=$(awk '/MemAvailable/ { print $2 * 1024 }' /proc/meminfo 2>/dev/null || echo "null")
  cpu_model=$(awk -F': ' '/^model name/ { print $2; exit }' /proc/cpuinfo 2>/dev/null \
    | sed 's/["\]/\\&/g' || echo "unknown")
  cpu_freq_mhz=$(awk -F': ' '/^cpu MHz/ { printf "%.0f", $2; exit }' /proc/cpuinfo 2>/dev/null)
  cpu_freq_mhz="${cpu_freq_mhz:-null}"
  disk_total_bytes=$(df -B1 /app 2>/dev/null | awk 'NR==2 { print $2 }' || echo "null")
  disk_avail_bytes=$(df -B1 /app 2>/dev/null | awk 'NR==2 { print $4 }' || echo "null")
  os_name=$(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME" | sed 's/["\]/\\&/g' || echo "unknown")

  local json="{\"cpu_cores\":$cpu_cores,\"arch\":\"$arch\",\"cpu_model\":\"$cpu_model\",\"cpu_freq_mhz\":$cpu_freq_mhz"
  json="$json,\"ram_bytes\":$ram_total_bytes,\"ram_avail_bytes\":$ram_avail_bytes"
  json="$json,\"disk_bytes\":$disk_total_bytes,\"disk_avail_bytes\":$disk_avail_bytes"
  json="$json,\"os\":\"$os_name\""

  local gpu_count gpu_name gpu_vram_bytes
  if gpu_count=$(nvidia-smi --query-gpu=count --format=csv,noheader 2>/dev/null | tail -1) && [ -n "$gpu_count" ]; then
    gpu_name=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1 | sed 's/["\]/\\&/g')
    gpu_vram_bytes=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null \
      | awk '{sum+=$1} END{printf "%d", sum * 1024 * 1024}')
    json="$json,\"gpu_count\":$gpu_count,\"gpu\":\"$gpu_name\",\"gpu_vram_bytes\":$gpu_vram_bytes"
  fi

  json="$json}"
  echo "$json"
}

METADATA=$(collect_metadata)
log "collected device metadata"

log "activating..."
response=$(api_call POST "/nodes/activate" \
  "{\"psk\":\"$NODE_PSK\",\"ecPublicKey\":\"$EC_PUBLIC_KEY\",\"metadata\":$METADATA}") \
  || die "activation failed"

CLIENT_CERT=$(echo "$response" | jq -r '.clientCert')
ROOT_CA=$(echo "$response" | jq -r '.rootCa')

[ -n "$CLIENT_CERT" ] && [ "$CLIENT_CERT" != "null" ] || die "missing clientCert"
[ -n "$ROOT_CA" ] && [ "$ROOT_CA" != "null" ] || die "missing rootCa"

save_cert "$CLIENT_CERT"

mkdir -p "$CA_DIR"
printf '%s\n' "$ROOT_CA" > "$CA_DIR/ca.crt"
chmod 644 "$CA_DIR/ca.crt"

log "activated successfully (certificate valid 7 days)"
