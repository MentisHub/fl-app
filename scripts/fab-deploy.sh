#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BACKEND_URL="${BACKEND_URL:-http://localhost:3000}"

build_fab() {
    cd "$PROJECT_ROOT"
    rm -f ./*.fab
    flwr build
    ls -t ./*.fab 2>/dev/null | head -n1
}

extract_metadata() {
    local fab_file=$1
    local fab_basename=$(basename "$fab_file" .fab)
    local fab_hash=$(echo "$fab_basename" | rev | cut -d'_' -f1 | rev)
    local fab_version=$(echo "$fab_basename" | rev | cut -d'_' -f2 | rev)
    echo "$fab_hash:$fab_version"
}

upload_to_backend() {
    local fab_file=$1
    local fab_metadata=$2
    local fab_hash=$(echo "$fab_metadata" | cut -d':' -f1)
    local fab_version=$(echo "$fab_metadata" | cut -d':' -f2)

    if [ -z "${SUPABASE_SERVICE_KEY:-}" ]; then
        echo "SUPABASE_SERVICE_KEY not set"
        exit 1
    fi

    if [ -z "${ORGANIZATION_ID:-}" ]; then
        echo "ORGANIZATION_ID not set"
        exit 1
    fi

    curl -X POST \
        "${BACKEND_URL}/organizations/${ORGANIZATION_ID}/fabs" \
        -H "Authorization: Bearer ${SUPABASE_SERVICE_KEY}" \
        -H "Content-Type: multipart/form-data" \
        -F "file=@${fab_file}" \
        -F "fabHash=${fab_hash}" \
        -F "fabVersion=${fab_version}"
}

main() {
    FAB_FILE=$(build_fab)
    [ -z "$FAB_FILE" ] && { echo "Build failed"; exit 1; }

    FAB_METADATA=$(extract_metadata "$FAB_FILE")
    FAB_HASH=$(echo "$FAB_METADATA" | cut -d':' -f1)
    FAB_VERSION=$(echo "$FAB_METADATA" | cut -d':' -f2)

    upload_to_backend "$FAB_FILE" "$FAB_METADATA"

    echo "FAB_ID=${FAB_HASH}"
    echo "FAB_VERSION=${FAB_VERSION}"
}

main "$@"
