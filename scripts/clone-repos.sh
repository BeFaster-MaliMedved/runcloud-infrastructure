#!/bin/bash
# Clones missing RunCloud repositories as siblings of runcloud-infrastructure.
# Uses SSH if GIT_PROTOCOL=ssh, otherwise HTTPS.
set -euo pipefail
source "$(dirname "$0")/repos.sh"

for repo in "${RUNCLOUD_REPOS[@]}"; do
    target="${RUNCLOUD_WORKSPACE}/${repo}"
    if [[ -d "${target}/.git" ]]; then
        echo "✓ ${repo} (already present)"
        continue
    fi
    if [[ "${GIT_PROTOCOL:-https}" == "ssh" ]]; then
        url="git@github.com:${RUNCLOUD_ORG}/${repo}.git"
    else
        url="https://github.com/${RUNCLOUD_ORG}/${repo}.git"
    fi
    git clone "${url}" "${target}"
done
