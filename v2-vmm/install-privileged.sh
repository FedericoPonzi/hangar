#!/bin/bash
# install-privileged.sh — one-time setup so run.sh never prompts for a password.
#
#   sudo ./install-privileged.sh               # install / update (re-run after git pull)
#   sudo ./install-privileged.sh --uninstall
#
# Copies vmm-priv and the setup/teardown scripts into a root-owned directory and
# lets the invoking user run exactly that vmm-priv without a password. The copies
# must be root-owned: a sudoers rule on a file you can edit would be a root shell.
set -euo pipefail

die() { echo "install-privileged.sh: $*" >&2; exit 1; }
if [ "${EUID}" -eq 0 ]; then
  PATH=/usr/sbin:/usr/bin:/sbin:/bin
elif [ -z "${INSTALL_PRIVILEGED_TEST:-}" ]; then
  die "must be run as root: sudo $0"
fi

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PRIV_DIR=${PRIV_DIR:-/usr/local/libexec/copilot-wrapper-v2}
SUDOERS_FILE=${SUDOERS_FILE:-/etc/sudoers.d/copilot-wrapper-v2}
# MUST match run.sh's priv_stamp.
SOURCES=(vmm-priv setup-net.sh setup-nfs.sh teardown-net.sh teardown-nfs.sh)

if [ "${1:-}" = --uninstall ]; then
  rm -f "${SUDOERS_FILE}"
  rm -rf "${PRIV_DIR}"
  echo "Removed ${SUDOERS_FILE} and ${PRIV_DIR}."
  exit 0
fi
[ "$#" -eq 0 ] || die "usage: sudo $0 [--uninstall]"

TARGET_USER=${SUDO_USER:-}
[[ "${TARGET_USER}" =~ ^[a-z_][a-z0-9_.-]*[$]?$ ]] && [ "${TARGET_USER}" != root ] \
  || die "run it with sudo from the user who will use run.sh (SUDO_USER='${TARGET_USER}')"

mkdir -p "${PRIV_DIR}"
for f in "${SOURCES[@]}"; do
  install -m 0755 "${SCRIPT_DIR}/${f}" "${PRIV_DIR}/${f}"
done
( cd "${PRIV_DIR}" && cat "${SOURCES[@]}" ) | sha256sum | cut -d' ' -f1 > "${PRIV_DIR}/VERSION"
chmod 0755 "${PRIV_DIR}"
chmod 0644 "${PRIV_DIR}/VERSION"
chown -R root:root "${PRIV_DIR}"

tmp=$(mktemp "${SUDOERS_FILE}.XXXXXX")
trap 'rm -f "${tmp}"' EXIT
printf '%s ALL=(root) NOPASSWD: %s\n' "${TARGET_USER}" "${PRIV_DIR}/vmm-priv" > "${tmp}"
chmod 0440 "${tmp}"
chown root:root "${tmp}"
visudo -cf "${tmp}" >/dev/null || die "generated sudoers entry failed validation; nothing installed"
mv -f "${tmp}" "${SUDOERS_FILE}"
trap - EXIT

echo "Installed ${PRIV_DIR}; ${TARGET_USER} can now run v2 without a sudo prompt."
