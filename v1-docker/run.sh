#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
IMAGE=fponzi-copilot
# run.sh [-w BRANCH] [PROJECT] [COMMAND...]
BRANCH=""
if [ "${1:-}" = -w ]; then
  [ "$#" -ge 2 ] || { echo "Error: -w needs a branch name." >&2; exit 1; }
  BRANCH=$2
  shift 2
fi
HOST_WORKDIR=$(realpath -e "${1:-.}") || exit 1
[ -d "${HOST_WORKDIR}" ] || { echo "Error: '${HOST_WORKDIR}' is not a directory." >&2; exit 1; }
shift 1 || true

# Which agent CLI to run (see common/harness.sh); all are in the image.
HARNESS=${HARNESS:-copilot}
# shellcheck source=../common/harness.sh
source "${SCRIPT_DIR}/../common/harness.sh"
if ! harness_load "${HARNESS}" /home/appuser; then
  echo "Error: unknown HARNESS '${HARNESS}' (supported: ${HARNESSES})" >&2
  exit 1
fi
if [ "${HARNESS}" = copilot ]; then
  AGENT_CONFIG_DIR=${AGENT_CONFIG_DIR:-${HOST_COPILOT_HOME:-"${HOME}/dev/copilot_config"}}
else
  AGENT_CONFIG_DIR=${AGENT_CONFIG_DIR:-"${HOME}/dev/${HARNESS}_config"}
fi
[ "$#" -gt 0 ] || set -- "${HARNESS_CMD[@]}"

# shellcheck source=../common/project.sh
source "${SCRIPT_DIR}/../common/project.sh"
project_setup "${HOST_WORKDIR}" "${BRANCH}" || exit 1
HOST_WORKDIR=${PROJECT_MOUNT}

mkdir -p "${AGENT_CONFIG_DIR}"

DOCKER_ARGS=(
  --rm -it
  --add-host host.docker.internal:host-gateway
  -e PUID="$(id -u)" -e PGID="$(id -g)"
  -v "${HOST_WORKDIR}":"${HOST_WORKDIR}"
  -v "${AGENT_CONFIG_DIR}":"/home/appuser/${HARNESS_CONFIG}"
  -w "${AGENT_CWD}"
)
for _env in "${HARNESS_ENV[@]}"; do DOCKER_ARGS+=(-e "${_env}"); done

# Clipboard support: instead of exposing the host display to the container, run a
# tiny host-side bridge that only sets the system clipboard. The container forwards
# copied text to it over a mounted unix socket (one-way: it can set the clipboard,
# but cannot read it, snoop input, or touch the display server).
CLIP_RUN_DIR="${XDG_RUNTIME_DIR:-/tmp/copilot-clip-$(id -u)}"
mkdir -p "${CLIP_RUN_DIR}" 2>/dev/null || true
CLIP_SOCK="${CLIP_RUN_DIR}/copilot-clip.sock"
CLIP_PID="${CLIP_RUN_DIR}/copilot-clip.pid"
CLIP_LOCK="${CLIP_RUN_DIR}/copilot-clip.lock"
CLIP_INST_DIR="${CLIP_RUN_DIR}/copilot-clip.instances"

# Stop the shared bridge once the last copilot-wrapper exits. A run.sh process
# lives exactly as long as its (foreground) container, so we ref-count instances
# by run.sh PID. Runs under the same flock as startup, so a concurrent start
# can't be torn down mid-flight (it re-registers and restarts as needed).
clip_registered=0
clip_stop_if_idle() {
  [ "${clip_registered}" -eq 1 ] || return 0
  (
    flock 9
    rm -f "${CLIP_INST_DIR}/$$"
    for f in "${CLIP_INST_DIR}"/*; do
      [ -e "${f}" ] || continue
      kill -0 "$(basename "${f}")" 2>/dev/null || rm -f "${f}"
    done
    if [ -z "$(ls -A "${CLIP_INST_DIR}" 2>/dev/null)" ]; then
      [ -f "${CLIP_PID}" ] && kill "$(cat "${CLIP_PID}" 2>/dev/null)" 2>/dev/null || true
      rm -f "${CLIP_PID}" "${CLIP_SOCK}"
    fi
  ) 9>"${CLIP_LOCK}"
}

if command -v wl-copy >/dev/null 2>&1 || command -v xclip >/dev/null 2>&1 \
    || command -v xsel >/dev/null 2>&1; then
  # Start the bridge once and reuse it across instances, and register this
  # instance. The flock serializes concurrent launches and shutdowns.
  (
    flock 9
    mkdir -p "${CLIP_INST_DIR}"
    touch "${CLIP_INST_DIR}/$$"
    if ! { [ -f "${CLIP_PID}" ] && kill -0 "$(cat "${CLIP_PID}" 2>/dev/null)" 2>/dev/null; }; then
      # 9>&- closes the inherited flock fd in the daemon, otherwise the long-lived
      # daemon would hold the lock forever and hang every future run.sh.
      setsid "${SCRIPT_DIR}/../common/clipboard/clip-bridge.py" "${CLIP_SOCK}" >/dev/null 2>&1 9>&- &
      echo $! > "${CLIP_PID}"
    fi
  ) 9>"${CLIP_LOCK}"
  clip_registered=1

  # Wait briefly for the daemon to create the socket before mounting it, so the
  # first run doesn't bind-mount a not-yet-existent path.
  for _ in $(seq 1 40); do
    [ -S "${CLIP_SOCK}" ] && break
    sleep 0.05
  done

  if [ -S "${CLIP_SOCK}" ]; then
    DOCKER_ARGS+=(
      -e DISPLAY=:0
      -e COPILOT_CLIP_SOCK=/run/copilot-clip.sock
      -v "${CLIP_SOCK}":/run/copilot-clip.sock
      -v "${SCRIPT_DIR}/../common/clipboard/clip-shim":/usr/local/bin/xclip:ro
    )
  else
    echo "run.sh: warning: clipboard bridge socket not ready; copy disabled this run." >&2
  fi
else
  echo "run.sh: note: no host clipboard tool found; copy-to-clipboard is disabled." >&2
  echo "        Install one to enable it, e.g.: sudo apt install wl-clipboard" >&2
fi

on_exit() {
  project_finish
  clip_stop_if_idle
}
trap on_exit EXIT
git_guard_start "${HOST_WORKDIR}"
docker run "${DOCKER_ARGS[@]}" "${IMAGE}" "$@"
