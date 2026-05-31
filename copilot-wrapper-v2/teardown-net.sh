#!/usr/bin/env bash
# teardown-net.sh — remove the bridge, tap pool, and NAT rules created by
# setup-net.sh. Requires root (run with sudo).
#
#   sudo ./teardown-net.sh
#   sudo TAP_POOL_SIZE=16 ./teardown-net.sh   # match the size you set up with
set -euo pipefail

BRIDGE=${BRIDGE:-fcbr0}
VM_SUBNET=${VM_SUBNET:-172.16.0.0/24}
TAP_PREFIX=${TAP_PREFIX:-fc-tap}
TAP_POOL_SIZE=${TAP_POOL_SIZE:-8}

if [ "$(id -u)" -ne 0 ]; then
  echo "This script must be run as root: sudo $0" >&2
  exit 1
fi

WAN_IFACE=${WAN_IFACE:-$(ip route show default | awk '{print $5; exit}')}

echo "Removing bridge '${BRIDGE}', tap pool, and NAT rules..."

if [ -n "${WAN_IFACE}" ]; then
  iptables -t nat -D POSTROUTING -s "${VM_SUBNET}" -o "${WAN_IFACE}" -j MASQUERADE 2>/dev/null || true
  iptables -D FORWARD -i "${BRIDGE}" -o "${WAN_IFACE}" -j ACCEPT 2>/dev/null || true
  iptables -D FORWARD -i "${WAN_IFACE}" -o "${BRIDGE}" \
    -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT 2>/dev/null || true
fi

i=0
while [ "${i}" -lt "${TAP_POOL_SIZE}" ]; do
  tap="${TAP_PREFIX}${i}"
  if ip link show "${tap}" >/dev/null 2>&1; then
    ip link del "${tap}"
  fi
  i=$(( i + 1 ))
done

if ip link show "${BRIDGE}" >/dev/null 2>&1; then
  ip link del "${BRIDGE}"
fi

# Restore ip_forward to the value setup-net.sh saved before it enabled forwarding,
# so we leave the host's sysctl as we found it. (If no saved value exists we leave
# it untouched rather than guess.)
STATE_DIR=${STATE_DIR:-/run/copilot-wrapper-v2}
IP_FORWARD_PREV="${STATE_DIR}/ip_forward.prev"
if [ -f "${IP_FORWARD_PREV}" ]; then
  prev=$(cat "${IP_FORWARD_PREV}" 2>/dev/null || echo "")
  case "${prev}" in
    0|1) sysctl -w net.ipv4.ip_forward="${prev}" >/dev/null 2>&1 || true ;;
  esac
  rm -f "${IP_FORWARD_PREV}"
fi

echo "Done."
