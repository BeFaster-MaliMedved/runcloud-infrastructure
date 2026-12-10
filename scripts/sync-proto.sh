#!/bin/bash
# Generates Python gRPC code from contracts/proto and vendors it into the services that use it,
# as <service>/runcloud_proto (like runcloud_auth: services never import each other's code; the
# contract is versioned here and each service builds on its own).
#
#   scripts/sync-proto.sh           regenerate and copy into the services
#   scripts/sync-proto.sh --check   exit 1 if a vendored copy differs from freshly generated code
#
# Needs grpcio-tools (pinned below): taken from `python3 -m grpc_tools.protoc` if installed with
# that exact version, otherwise run through `uv tool run`. The services pin grpcio/protobuf
# versions that are compatible with the generated code (generated with grpcio-tools 1.86.0,
# protobuf 7.x runtime).
set -euo pipefail
source "$(dirname "$0")/repos.sh"

GRPCIO_TOOLS_VERSION="1.86.0"
GRPC_SERVICES=(runcloud-activity-service runcloud-progress-service)
root="$(cd "$(dirname "$0")/.." && pwd)"
mode="${1:-sync}"
status=0

protoc() {
    if python3 -c "import grpc_tools, importlib.metadata as m; assert m.version('grpcio-tools') == '${GRPCIO_TOOLS_VERSION}'" 2>/dev/null; then
        python3 -m grpc_tools.protoc "$@"
    else
        uv tool run --quiet --from "grpcio-tools==${GRPCIO_TOOLS_VERSION}" python -m grpc_tools.protoc "$@"
    fi
}

work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
# Map the proto directory to the Python package "runcloud_proto" (wire names stay
# runcloud.activity.v1.ActivityService).
(cd "${root}" && protoc -Iruncloud_proto=contracts/proto/runcloud/activity/v1 \
    --python_out="${work}" --pyi_out="${work}" --grpc_python_out="${work}" \
    runcloud_proto/activity_service.proto)
cat > "${work}/runcloud_proto/__init__.py" <<'PY'
"""Generated gRPC code for runcloud.activity.v1 (do not edit).

Source: runcloud-infrastructure/contracts/proto/runcloud/activity/v1/activity_service.proto,
generated and vendored by runcloud-infrastructure/scripts/sync-proto.sh.
"""
PY

for repo in "${GRPC_SERVICES[@]}"; do
    target="${RUNCLOUD_WORKSPACE}/${repo}/runcloud_proto"
    if [[ "${mode}" == "--check" ]]; then
        if diff -r -q -x __pycache__ "${work}/runcloud_proto" "${target}" >/dev/null 2>&1; then
            echo "✓ ${repo}: runcloud_proto matches the contract"
        else
            echo "✗ ${repo}: runcloud_proto differs from contracts/proto (run scripts/sync-proto.sh)"
            status=1
        fi
    else
        rm -rf "${target}"
        cp -r "${work}/runcloud_proto" "${target}"
        echo "synced ${repo}/runcloud_proto"
    fi
done
exit "${status}"
