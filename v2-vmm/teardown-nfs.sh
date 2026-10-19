#!/usr/bin/env bash
# teardown-nfs.sh — undo setup-nfs.sh: remove the firewall rule, drop any leftover
# per-VM exports/bind-mounts, and clear the ready marker. Leaves the
# nfs-kernel-server package/service installed. Requires root (sudo).
#
#   sudo ./teardown-nfs.sh
set -euo pipefail

VM_SUBNET=${VM_SUBNET:-172.16.0.0/24}
BRIDGE=${BRIDGE:-fcbr0}
BRIDGE_IP=${BRIDGE_IP:-172.16.0.1}
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
STAGING_ROOT=${STAGING_ROOT:-/run/copilot-wrapper-v2}
READY_MARKER="${STAGING_ROOT}/nfs-ready"
LEGACY_EXPORTS_FILE=/etc/exports.d/copilot-wrapper-v2.exports
LEGACY_STATE_FILE="${SCRIPT_DIR}/run/nfs-export-root"
LEGACY_MARKER="${SCRIPT_DIR}/run/nfs-ready"

if [ "$(id -u)" -ne 0 ]; then
  echo "This script must be run as root: sudo $0" >&2
  exit 1
fi

echo "Removing NFS firewall rule and any leftover per-VM exports..."

# Unexport + unmount any staging dirs a crashed run.sh may have left behind.
if [ -d "${STAGING_ROOT}" ]; then
  while IFS= read -r d; do
    [ -n "${d}" ] || continue
    exportfs -u "*:${d}" 2>/dev/null || true
    umount "${d}" 2>/dev/null || umount -l "${d}" 2>/dev/null || true
    rmdir "${d}" 2>/dev/null || true
    rmdir "$(dirname "${d}")" 2>/dev/null || true
  done < <(find "${STAGING_ROOT}" -mindepth 2 -maxdepth 2 -type d \( -name project -o -name config \) 2>/dev/null)
  # NOTE: do NOT `rm -rf "${STAGING_ROOT}"` — setup-net.sh keeps ip_forward.prev
  # under the same dir, and teardown-net.sh (which usually runs AFTER us) needs it
  # to restore the host's forwarding setting. Remove only NFS-owned markers below.
fi

exportfs -ra 2>/dev/null || true
# Remove the current gateway-scoped rule; also try the legacy forms so an
# upgrade from an older setup-nfs.sh doesn't leave a stale ACCEPT behind.
iptables -D INPUT -i "${BRIDGE}" -s "${VM_SUBNET}" -d "${BRIDGE_IP}" -p tcp --dport 2049 -j ACCEPT 2>/dev/null || true
iptables -D INPUT -i "${BRIDGE}" -s "${VM_SUBNET}" -p tcp --dport 2049 -j ACCEPT 2>/dev/null || true
iptables -D INPUT -s "${VM_SUBNET}" -p tcp --dport 2049 -j ACCEPT 2>/dev/null || true

rm -f "${READY_MARKER}" "${LEGACY_MARKER}" "${LEGACY_EXPORTS_FILE}" "${LEGACY_STATE_FILE}"
echo "Done."
