#!/usr/bin/env bash
set -euo pipefail

IMAGE=${1:-fponzi-copilot}
HOST_WORKDIR=${2:-$(pwd)}

shift 2 || true

HOST_GH_CONFIG=${HOST_GH_CONFIG:-"${HOME}/.config/gh-copilot"}
HOST_COPILOT_CONFIG=${HOST_COPILOT_CONFIG:-"${HOME}/.config/github-copilot-cli-docker"}

mkdir -p "${HOST_GH_CONFIG}" "${HOST_COPILOT_CONFIG}"

docker run --rm -it \
  -e PUID="$(id -u)" -e PGID="$(id -g)" \
  -v "${HOST_WORKDIR}":/work \
  -v "${HOST_GH_CONFIG}":/home/appuser/.config/gh \
  -v "${HOST_COPILOT_CONFIG}":/home/appuser/.config/github-copilot-cli \
  -w /work \
  "${IMAGE}" "$@"