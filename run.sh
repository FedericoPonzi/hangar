#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
IMAGE=fponzi-copilot
HOST_WORKDIR=${1:-$(pwd)}

shift 1 || true

HOST_COPILOT_HOME=${HOST_COPILOT_HOME:-"${HOME}/dev/copilot_config"}
WORKDIR_NAME=$(basename "${HOST_WORKDIR}")
BRIDGE_DIR=${COPILOT_BRIDGE_DIR:-"${HOME}/.copilot-clipboard-bridge"}
HOST_CLIPBOARD_FIFO=${COPILOT_CLIPBOARD_FIFO:-"${BRIDGE_DIR}/clipboard.fifo"}
BRIDGE_SCRIPT="${SCRIPT_DIR}/clipboard/host-clipboard-bridge.sh"
BRIDGE_ACTIVE=0

mkdir -p "${HOST_COPILOT_HOME}"

DOCKER_ARGS=(
  --rm -it
  --add-host host.docker.internal:host-gateway
  -e PUID="$(id -u)" -e PGID="$(id -g)"
  -v "${HOST_WORKDIR}":"/work/${WORKDIR_NAME}"
  -v "${HOST_COPILOT_HOME}":/home/appuser/.copilot
  -w "/work/${WORKDIR_NAME}"
)

if COPILOT_BRIDGE_DIR="${BRIDGE_DIR}" COPILOT_CLIPBOARD_FIFO="${HOST_CLIPBOARD_FIFO}" "${BRIDGE_SCRIPT}" --ensure-running >/dev/null 2>&1; then
  COPILOT_BRIDGE_DIR="${BRIDGE_DIR}" "${BRIDGE_SCRIPT}" --inc-ref
  BRIDGE_ACTIVE=1
  DOCKER_ARGS+=(
    -e COPILOT_CLIPBOARD_FIFO=/tmp/copilot-clipboard-bridge.fifo
    -v "${HOST_CLIPBOARD_FIFO}:/tmp/copilot-clipboard-bridge.fifo"
  )
fi

dec_ref() {
  if [ "${BRIDGE_ACTIVE}" = "1" ]; then
    BRIDGE_ACTIVE=0
    COPILOT_BRIDGE_DIR="${BRIDGE_DIR}" "${BRIDGE_SCRIPT}" --dec-ref 2>/dev/null || true
    COPILOT_BRIDGE_DIR="${BRIDGE_DIR}" "${BRIDGE_SCRIPT}" --stop-if-idle 2>/dev/null || true
  fi
}
trap dec_ref EXIT INT TERM HUP

docker run "${DOCKER_ARGS[@]}" "${IMAGE}" "$@"
