#!/usr/bin/env bash
# teardown-net.sh — remove the bridge, tap pool, and NAT rules created by
# setup-net.sh. Requires root (run with sudo).
#
#   sudo ./teardown-net.sh              # removes every tap, whatever the pool size
set -euo pipefail

BRIDGE=${BRIDGE:-fcbr0}
VM_SUBNET=${VM_SUBNET:-172.16.0.0/24}
TAP_PREFIX=${TAP_PREFIX:-fc-tap}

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

for tap in $(ip -o link show | awk -F': ' '{print $2}' | sed 's/@.*//' | grep -E "^${TAP_PREFIX}[0-9]+$"); do
  ip link del "${tap}"
done

if ip link show "${BRIDGE}" >/dev/null 2>&1; then
  ip link del "${BRIDGE}"
fi

# Remove only our rules, after disconnecting the guests.
iptables -D FORWARD -i "${BRIDGE}" -j CW2-LAN 2>/dev/null || true
iptables -D INPUT -i "${BRIDGE}" -j CW2-HOST 2>/dev/null || true
for chain in CW2-LAN CW2-HOST; do
  iptables -F "${chain}" 2>/dev/null || true
  iptables -X "${chain}" 2>/dev/null || true
done
for chain in INPUT FORWARD; do
  ip6tables -D "${chain}" -i "${BRIDGE}" -j DROP 2>/dev/null || true
done

# Restore ip_forward to the value setup-net.sh saved before it enabled forwarding,
# so we leave the host's sysctl as we found it. (If no saved value exists we leave
# it untouched rather than guess.)
STATE_DIR=${STATE_DIR:-/run/copilot-wrapper-v2}
rm -f "${STATE_DIR}/lan-block-v1" "${STATE_DIR}/lan-block-v2"
IP_FORWARD_PREV="${STATE_DIR}/ip_forward.prev"
if [ -f "${IP_FORWARD_PREV}" ]; then
  prev=$(cat "${IP_FORWARD_PREV}" 2>/dev/null || echo "")
  case "${prev}" in
    0|1) sysctl -w net.ipv4.ip_forward="${prev}" >/dev/null 2>&1 || true ;;
  esac
  rm -f "${IP_FORWARD_PREV}"
fi

echo "Done."
