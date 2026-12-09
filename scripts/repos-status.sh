#!/bin/bash
# Shows that each repository is an independent Git repository with its own branch and state.
set -euo pipefail
source "$(dirname "$0")/repos.sh"

printf "%-28s %-10s %-10s %-9s %s\n" REPOSITORY BRANCH HEAD CHANGES REMOTE
for repo in "${RUNCLOUD_REPOS[@]}"; do
    dir="${RUNCLOUD_WORKSPACE}/${repo}"
    if [[ ! -d "${dir}/.git" ]]; then
        printf "%-28s %s\n" "${repo}" "(missing – run make clone)"
        continue
    fi
    branch=$(git -C "${dir}" rev-parse --abbrev-ref HEAD)
    head=$(git -C "${dir}" rev-parse --short HEAD 2>/dev/null || echo "-")
    changes=$(git -C "${dir}" status --porcelain | wc -l | tr -d ' ')
    remote=$(git -C "${dir}" remote get-url origin 2>/dev/null || echo "-")
    printf "%-28s %-10s %-10s %-9s %s\n" "${repo}" "${branch}" "${head}" "${changes}" "${remote}"
done
