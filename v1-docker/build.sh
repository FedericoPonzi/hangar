#!/usr/bin/env bash
set -euo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
IMAGE_TAG=fponzi-copilot
COPILOT_VERSION=${1:-${COPILOT_VERSION:-}}
BUILD_ARGS=()
if [ -n "${COPILOT_VERSION}" ]; then
  BUILD_ARGS+=(--build-arg "COPILOT_VERSION=${COPILOT_VERSION}")
fi

docker build --file "${REPO_DIR}/common/Dockerfile" --target v1 \
  "${BUILD_ARGS[@]}" -t "${IMAGE_TAG}" "${REPO_DIR}"
