#!/usr/bin/env bash
# setup-nfs.sh — enable the host NFS server so microVMs can LIVE-mount projects.
# Requires root (sudo). Run once per host boot.
#
#   sudo ./setup-nfs.sh
#
# This NO LONGER exports any directory. Each `run.sh` dynamically exports ONLY the
# single project folder you pass, and ONLY to that one VM's IP, then unexports it
# on exit (see run.sh). Nothing else on your filesystem is ever shared.
set -euo pipefail

VM_SUBNET=${VM_SUBNET:-172.16.0.0/24}
# Must match setup-net.sh's bridge so the NFS firewall rule only accepts traffic
# arriving on the VM bridge (not, say, a spoofed source IP from another iface).
BRIDGE=${BRIDGE:-fcbr0}
BRIDGE_IP=${BRIDGE_IP:-172.16.0.1}
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# Readiness marker lives on tmpfs (/run) so it disappears on reboot along with the
# NFS service / firewall rule this script sets up — keeping run.sh's auto-setup
# check honest. MUST match run.sh's NFS_READY_MARKER.
STAGING_ROOT=${STAGING_ROOT:-/run/copilot-wrapper-v2}
READY_MARKER="${STAGING_ROOT}/nfs-ready"
LEGACY_MARKER="${SCRIPT_DIR}/run/nfs-ready"
# Old static export file from earlier versions — remove if present.
LEGACY_EXPORTS_FILE=/etc/exports.d/copilot-wrapper-v2.exports

if [ "$(id -u)" -ne 0 ]; then
  echo "This script must be run as root: sudo $0" >&2
  exit 1
fi

# Ensure the NFS server is installed.
if ! command -v exportfs >/dev/null 2>&1; then
  echo "==> Installing nfs-kernel-server..."
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends nfs-kernel-server
fi

# Drop any leftover static export from older versions (we no longer export $HOME).
if [ -f "${LEGACY_EXPORTS_FILE}" ]; then
  echo "==> Removing legacy full-\$HOME export (${LEGACY_EXPORTS_FILE})"
  rm -f "${LEGACY_EXPORTS_FILE}"
fi

echo "==> Starting NFS server (per-project exports are added at run time)"
systemctl enable --now nfs-server 2>/dev/null \
  || systemctl enable --now nfs-kernel-server 2>/dev/null \
  || service nfs-kernel-server start 2>/dev/null || true

# Prefer numeric id mapping (no idmapd dependency): the guest's appuser maps to
# the host user by raw UID/GID.
echo Y > /sys/module/nfsd/parameters/nfs4_disable_idmapping 2>/dev/null || true
exportfs -ra 2>/dev/null || true

# Allow guest -> host NFS (host INPUT traffic, not FORWARD). NFSv4 is a single TCP
# port (2049); no rpcbind/mountd/statd needed. Scoped to the VM bridge interface
# AND the VM subnet so off-bridge hosts can't reach nfsd even if they spoof a
# 172.16.0.x source. Per-VM access is still gated by the dynamic exportfs ACL
# (specific client IP + specific path) added by run.sh.
iptables -C INPUT -i "${BRIDGE}" -s "${VM_SUBNET}" -d "${BRIDGE_IP}" -p tcp --dport 2049 -j ACCEPT 2>/dev/null \
  || iptables -I INPUT 1 -i "${BRIDGE}" -s "${VM_SUBNET}" -d "${BRIDGE_IP}" -p tcp --dport 2049 -j ACCEPT

# Verify the kernel NFS server is actually serving v4 on TCP/2049 before we
# declare readiness. `systemctl enable --now` can exit 0 while nfsd fails to
# bind — which would later surface only as an opaque guest mount failure.
nfsd_listening() {
  { command -v ss >/dev/null 2>&1 && ss -H -ltn 2>/dev/null | grep -q ':2049[[:space:]]'; } && return 0
  { command -v netstat >/dev/null 2>&1 && netstat -ltn 2>/dev/null | grep -q ':2049[[:space:]]'; } && return 0
  grep -q '+4' /proc/fs/nfsd/versions 2>/dev/null && return 0
  return 1
}
if ! nfsd_listening; then
  echo "==> nfsd not listening on 2049 yet; restarting service..."
  systemctl restart nfs-server 2>/dev/null \
    || systemctl restart nfs-kernel-server 2>/dev/null \
    || service nfs-kernel-server restart 2>/dev/null || true
  for _ in 1 2 3 4 5; do nfsd_listening && break; sleep 1; done
fi
if ! nfsd_listening; then
  echo "ERROR: the NFS server is not listening on TCP/2049 after restart." >&2
  echo "       The guest project mount would fail, so NOT marking NFS ready." >&2
  echo "       Check: systemctl status nfs-server ; lsmod | grep nfsd ; journalctl -u nfs-server" >&2
  exit 1
fi

# Marker so run.sh knows the server is ready (on tmpfs; gone on reboot).
mkdir -p "${STAGING_ROOT}"
chmod 0755 "${STAGING_ROOT}"
: > "${READY_MARKER}"
chmod 0644 "${READY_MARKER}"
rm -f "${LEGACY_MARKER}" 2>/dev/null || true

echo "Done. NFS server ready. run.sh will export each project just-in-time."
echo "Tear down later with: sudo ./teardown-nfs.sh"
