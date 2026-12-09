#!/bin/bash
# Copies the canonical runcloud_auth package (auth/src/runcloud_auth) into every service
# repository as <service>/runcloud_auth. Services never import code from each other; this shared
# library is versioned here and vendored into each service so that each one builds on its own.
#
#   scripts/sync-auth.sh           copy into all sibling service repositories
#   scripts/sync-auth.sh --check   exit 1 if any copy differs from the canonical source
set -euo pipefail
source "$(dirname "$0")/repos.sh"

source_dir="$(cd "$(dirname "$0")/.." && pwd)/auth/src/runcloud_auth"
mode="${1:-sync}"
status=0

for repo in "${RUNCLOUD_PYTHON_SERVICES[@]}"; do
    target="${RUNCLOUD_WORKSPACE}/${repo}/runcloud_auth"
    if [[ "${mode}" == "--check" ]]; then
        if diff -r -q -x __pycache__ "${source_dir}" "${target}" >/dev/null 2>&1; then
            echo "✓ ${repo}: runcloud_auth is in sync"
        else
            echo "✗ ${repo}: runcloud_auth differs from runcloud-infrastructure/auth (run scripts/sync-auth.sh)"
            status=1
        fi
    else
        rm -rf "${target}"
        mkdir -p "${target}"
        (cd "${source_dir}" && find . -name '*.py' -print0 | xargs -0 -I{} cp --parents {} "${target}/")
        echo "synced ${repo}/runcloud_auth"
    fi
done
exit "${status}"
