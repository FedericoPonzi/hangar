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

# Clipboard support: forward the host X11 (or XWayland) display so Copilot's
# native clipboard backend can write to the real system clipboard. Most terminals
# do not honor the OSC 52 escape sequence, so display forwarding is the reliable path.
XAUTH_FILE=""
cleanup() { [ -n "${XAUTH_FILE}" ] && rm -f "${XAUTH_FILE}"; }
trap cleanup EXIT

if [ -n "${DISPLAY:-}" ] && [ -d /tmp/.X11-unix ]; then
  DOCKER_ARGS+=(
    -e DISPLAY="${DISPLAY}"
    -v /tmp/.X11-unix:/tmp/.X11-unix:ro
  )
  # Build a hostname-independent ("wildcard") Xauthority cookie so the X server
  # accepts connections from inside the container (which has a different hostname).
  if command -v xauth >/dev/null 2>&1; then
    XAUTH_FILE=$(mktemp /tmp/.copilot-xauth.XXXXXX)
    if xauth nlist "${DISPLAY}" 2>/dev/null | sed -e 's/^..../ffff/' \
        | xauth -f "${XAUTH_FILE}" nmerge - 2>/dev/null && [ -s "${XAUTH_FILE}" ]; then
      chmod 644 "${XAUTH_FILE}"
      DOCKER_ARGS+=(
        -v "${XAUTH_FILE}":"${XAUTH_FILE}":ro
        -e XAUTHORITY="${XAUTH_FILE}"
      )
    else
      rm -f "${XAUTH_FILE}"; XAUTH_FILE=""
      echo "run.sh: warning: could not build Xauthority cookie; clipboard may not work." >&2
      echo "        Try running 'xhost +SI:localuser:$(id -un)' on the host, then retry." >&2
    fi
  else
    echo "run.sh: note: 'xauth' not found on host; clipboard may need 'xhost +local:' to work." >&2
  fi
fi

docker run "${DOCKER_ARGS[@]}" "${IMAGE}" "$@"
