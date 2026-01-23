#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BACKEND_URL="${BACKEND_URL:-https://localhost:3000}"

build_fab() {
    cd "$PROJECT_ROOT"
    rm -f ./*.fab
    flwr build >&2
    ls -t ./*.fab 2>/dev/null | head -n1
}

upload_default_fab() {
    local fab_file=$1

    if [ -z "${SUPABASE_SERVICE_KEY:-}" ]; then
        echo "SUPABASE_SERVICE_KEY not set"
        exit 1
    fi

    echo "Uploading default FAB: $(basename "$fab_file")"

    local http_code=$(curl -s -o /tmp/fab_response.json -w "%{http_code}" -k -X POST \
        "${BACKEND_URL}/fabs/default" \
        -H "Authorization: Bearer ${SUPABASE_SERVICE_KEY}" \
        -H "Content-Type: multipart/form-data" \
        -F "file=@${fab_file}" \
        -F "description=${FAB_DESCRIPTION:-}")

    if [ "$http_code" -eq 200 ] || [ "$http_code" -eq 201 ]; then
        echo "Default FAB uploaded successfully"
        jq '.' /tmp/fab_response.json
    else
        echo "Failed to upload default FAB. HTTP $http_code"
        cat /tmp/fab_response.json
        exit 1
    fi
}

main() {
    FAB_FILE=$(build_fab)
    [ -z "$FAB_FILE" ] && { echo "Build failed"; exit 1; }

    upload_default_fab "$FAB_FILE"
}

main "$@"
