#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
IMAGE=fponzi-copilot
HOST_WORKDIR=${1:-$(pwd)}

shift 1 || true

HOST_COPILOT_HOME=${HOST_COPILOT_HOME:-"${HOME}/dev/copilot_config"}
WORKDIR_NAME=$(basename "${HOST_WORKDIR}")

mkdir -p "${HOST_COPILOT_HOME}"

DOCKER_ARGS=(
  --rm -it
  --add-host host.docker.internal:host-gateway
  -e PUID="$(id -u)" -e PGID="$(id -g)"
  -v "${HOST_WORKDIR}":"/work/${WORKDIR_NAME}"
  -v "${HOST_COPILOT_HOME}":/home/appuser/.copilot
  -w "/work/${WORKDIR_NAME}"
)

docker run "${DOCKER_ARGS[@]}" "${IMAGE}" "$@"
