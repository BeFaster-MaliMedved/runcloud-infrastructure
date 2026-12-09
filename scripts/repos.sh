#!/bin/bash
# Shared list of RunCloud repositories (sourced by the other scripts).
RUNCLOUD_ORG="BeFaster-MaliMedved"
RUNCLOUD_REPOS=(
    runcloud-user-service
    runcloud-activity-service
    runcloud-training-service
    runcloud-coach-service
    runcloud-progress-service
    runcloud-frontend
    runcloud-infrastructure
)
RUNCLOUD_PYTHON_SERVICES=("${RUNCLOUD_REPOS[@]:0:5}")
RUNCLOUD_WORKSPACE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
