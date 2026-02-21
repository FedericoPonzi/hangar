#!/usr/bin/env bash
set -euo pipefail

PUID=${PUID:-1000}
PGID=${PGID:-1000}
USERNAME=appuser
HOME_DIR="/home/${USERNAME}"

# Ensure config dirs exist (they may be empty bind-mounts)
mkdir -p "${HOME_DIR}/.copilot"

# Adjust GID if needed
CURRENT_GID=$(id -g "${USERNAME}" 2>/dev/null || echo "")
if [ -n "${CURRENT_GID}" ] && [ "${PGID}" != "${CURRENT_GID}" ]; then
  # Remove conflicting group if the target GID is taken
  CONFLICT_GROUP=$(getent group "${PGID}" 2>/dev/null | cut -d: -f1 || true)
  if [ -n "${CONFLICT_GROUP}" ] && [ "${CONFLICT_GROUP}" != "appuser" ]; then
    groupmod -g "9${PGID}" "${CONFLICT_GROUP}" 2>/dev/null || true
  fi
  groupmod -g "${PGID}" "$(id -gn "${USERNAME}")" 2>/dev/null || true
fi

# Adjust UID if needed
CURRENT_UID=$(id -u "${USERNAME}" 2>/dev/null || echo "")
if [ -n "${CURRENT_UID}" ] && [ "${PUID}" != "${CURRENT_UID}" ]; then
  # Remove conflicting user if the target UID is taken
  CONFLICT_USER=$(getent passwd "${PUID}" 2>/dev/null | cut -d: -f1 || true)
  if [ -n "${CONFLICT_USER}" ] && [ "${CONFLICT_USER}" != "${USERNAME}" ]; then
    usermod -u "9${PUID}" "${CONFLICT_USER}" 2>/dev/null || true
  fi
  usermod -u "${PUID}" "${USERNAME}" 2>/dev/null || true
fi

# Fix ownership of home directory
chown -R "${PUID}:${PGID}" "${HOME_DIR}" 2>/dev/null || true

# Update Copilot CLI to the latest version before starting
npm update -g @github/copilot 2>/dev/null || true

exec gosu "${USERNAME}" "$@"