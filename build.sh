#!/usr/bin/env bash
set -euo pipefail

IMAGE_TAG=fponzi-copilot
COPILOT_VERSION=${1:-${COPILOT_VERSION:-latest}}

docker build --no-cache --build-arg COPILOT_VERSION="${COPILOT_VERSION}" \
  -t "${IMAGE_TAG}" .

