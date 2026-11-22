#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
IMAGE_TAG=fponzi-copilot
COPILOT_VERSION=${1:-${COPILOT_VERSION:-1.0.112}}

docker build --build-arg COPILOT_VERSION="${COPILOT_VERSION}" \
  -t "${IMAGE_TAG}" "${SCRIPT_DIR}"
