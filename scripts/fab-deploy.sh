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
    local fab_hash=$(echo "$fab_basename" | rev | cut -d'.' -f1 | rev)
    local fab_version=$(echo "$fab_basename" | rev | cut -d'.' -f2 | rev | tr '-' '.')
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

    if [ -z "${FAB_NAME:-}" ]; then
        echo "FAB_NAME not set"
        exit 1
    fi

    echo "Uploading FAB: ${FAB_NAME}"

    local http_code=$(curl -s -o /tmp/fab_response.json -w "%{http_code}" -X POST \
        "${BACKEND_URL}/organizations/${ORGANIZATION_ID}/fabs" \
        -H "Authorization: Bearer ${SUPABASE_SERVICE_KEY}" \
        -H "Content-Type: multipart/form-data" \
        -F "file=@${fab_file}" \
        -F "name=${FAB_NAME}" \
        -F "description=${FAB_DESCRIPTION:-}" \
        -F "fabHash=${fab_hash}" \
        -F "version=${fab_version}" \
        -F "isPublic=${IS_PUBLIC:-false}")

    if [ "$http_code" -eq 200 ] || [ "$http_code" -eq 201 ]; then
        echo "FAB uploaded successfully"
        jq '.' /tmp/fab_response.json
    else
        echo "Failed to upload FAB. HTTP $http_code"
        cat /tmp/fab_response.json
        exit 1
    fi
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
