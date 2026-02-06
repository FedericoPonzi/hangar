#!/usr/bin/env bash
set -euo pipefail

IMAGE=${1:-fponzi-copilot}
HOST_WORKDIR=${2:-$(pwd)}

shift 2 || true

HOST_COPILOT_HOME=${HOST_COPILOT_HOME:-"${HOME}/dev/copilot_config"}

mkdir -p "${HOST_COPILOT_HOME}"

docker run --rm -it \
  -e PUID="$(id -u)" -e PGID="$(id -g)" \
  -v "${HOST_WORKDIR}":/work \
  -v "${HOST_COPILOT_HOME}":/home/appuser/.copilot \
  -w /work \
  "${IMAGE}" "$@"