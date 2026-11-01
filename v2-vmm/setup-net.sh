#!/usr/bin/env bash
# setup-net.sh — create a host bridge + a POOL of tap devices + NAT so several
# microVMs can reach the internet (GitHub auth + Copilot API) at the same time.
# Requires root (run with sudo). Run once per host boot.
#
#   sudo ./setup-net.sh                 # default pool of 8 taps
#   sudo TAP_POOL_SIZE=16 ./setup-net.sh # grow it (TAP_POOL_SIZE=16 ./doctor.sh --fix does this)
#
# All VMs share one bridge (the gateway). Each running VM claims one tap from the
# pool and gets a distinct guest IP, so you can run many copilot-wrapper-v2
# instances concurrently; run.sh uses every tap that exists. Values here MUST match
# run.sh / vm-init.sh.
set -euo pipefail

BRIDGE=${BRIDGE:-fcbr0}
BRIDGE_IP=${BRIDGE_IP:-172.16.0.1}
BRIDGE_CIDR=${BRIDGE_CIDR:-24}
VM_SUBNET=${VM_SUBNET:-172.16.0.0/24}
TAP_PREFIX=${TAP_PREFIX:-fc-tap}
TAP_POOL_SIZE=${TAP_POOL_SIZE:-8}
# 1-200: guest IPs are 172.16.0.(10+slot) and vmm-priv accepts slots up to 200.
if ! [[ "${TAP_POOL_SIZE}" =~ ^[1-9][0-9]{0,2}$ ]] || [ "${TAP_POOL_SIZE}" -gt 200 ]; then
  echo "TAP_POOL_SIZE must be 1-200 (got '${TAP_POOL_SIZE}')." >&2
  exit 1
fi

if [ "$(id -u)" -ne 0 ]; then
  echo "This script must be run as root: sudo $0" >&2
  exit 1
fi

# The unprivileged user that will own the taps (so run.sh can use them w/o root).
TAP_USER=${SUDO_USER:-$(id -un)}

# Egress interface = the one carrying the default route.
WAN_IFACE=${WAN_IFACE:-$(ip route show default | awk '{print $5; exit}')}
if [ -z "${WAN_IFACE}" ]; then
  echo "Could not detect the WAN/egress interface. Set WAN_IFACE=... and retry." >&2
  exit 1
fi

echo "Setting up bridge '${BRIDGE}' (${BRIDGE_IP}/${BRIDGE_CIDR}) + ${TAP_POOL_SIZE} taps, NAT'd via '${WAN_IFACE}'..."

STATE_DIR=${STATE_DIR:-/run/copilot-wrapper-v2}
mkdir -p "${STATE_DIR}"
rm -f "${STATE_DIR}/lan-block-v1" "${STATE_DIR}/lan-block-v2"

# Bridge (idempotent) -------------------------------------------------------
if ! ip link show "${BRIDGE}" >/dev/null 2>&1; then
  ip link add name "${BRIDGE}" type bridge
fi
ip addr replace "${BRIDGE_IP}/${BRIDGE_CIDR}" dev "${BRIDGE}"
ip link set "${BRIDGE}" up

# Tap pool (idempotent) -----------------------------------------------------
i=0
while [ "${i}" -lt "${TAP_POOL_SIZE}" ]; do
  tap="${TAP_PREFIX}${i}"
  if ! ip link show "${tap}" >/dev/null 2>&1; then
    ip tuntap add dev "${tap}" mode tap user "${TAP_USER}"
  fi
  ip link set "${tap}" master "${BRIDGE}"
  ip link set "${tap}" up
  i=$(( i + 1 ))
done

# Forwarding + NAT ----------------------------------------------------------
# Save the previous ip_forward value the FIRST time we enable it so teardown can
# restore the host to how it found it (don't clobber a saved value on re-runs).
IP_FORWARD_PREV="${STATE_DIR}/ip_forward.prev"
if [ ! -f "${IP_FORWARD_PREV}" ]; then
  sysctl -n net.ipv4.ip_forward > "${IP_FORWARD_PREV}" 2>/dev/null || echo 0 > "${IP_FORWARD_PREV}"
fi
sysctl -w net.ipv4.ip_forward=1 >/dev/null

# Match the ingress interface, not the source address: guest root can spoof IPs.
# Install ahead of existing ACCEPT rules (including established connections).
iptables -N CW2-LAN 2>/dev/null || iptables -F CW2-LAN
for subnet in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 \
    169.254.0.0/16 172.16.0.0/12 192.168.0.0/16 224.0.0.0/4 240.0.0.0/4; do
  iptables -A CW2-LAN -d "${subnet}" -j DROP
done
# Also cover LANs using public IPv4 addresses, not just RFC1918 networks.
LINK_ROUTES=$(ip -4 route show scope link)
while read -r subnet rest; do
  [[ "${subnet}" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+(/[0-9]+)?$ ]] || continue
  iptables -A CW2-LAN -d "${subnet}" -j DROP
done <<< "${LINK_ROUTES}"
iptables -C FORWARD -i "${BRIDGE}" -j CW2-LAN 2>/dev/null \
  || iptables -I FORWARD 1 -i "${BRIDGE}" -j CW2-LAN

# Host services remain reachable on the VM gateway (NFS and existing MCPs), but
# not via the host's LAN/VPN addresses. INPUT is separate from routed traffic.
iptables -N CW2-HOST 2>/dev/null || iptables -F CW2-HOST
iptables -A CW2-HOST -d "${BRIDGE_IP}" -j RETURN
# Emulator adbd exposed on the host's Docker bridge; no routed LAN exception.
iptables -A CW2-HOST -d 172.17.0.1 -p tcp --dport 5555 -j RETURN
iptables -A CW2-HOST -j DROP
iptables -C INPUT -i "${BRIDGE}" -j CW2-HOST 2>/dev/null \
  || iptables -I INPUT 1 -i "${BRIDGE}" -j CW2-HOST

# v2 uses IPv4. Block IPv6 at the host too, even if guest root configures it.
for chain in INPUT FORWARD; do
  ip6tables -C "${chain}" -i "${BRIDGE}" -j DROP 2>/dev/null \
    || ip6tables -I "${chain}" 1 -i "${BRIDGE}" -j DROP
done

iptables -t nat -C POSTROUTING -s "${VM_SUBNET}" -o "${WAN_IFACE}" -j MASQUERADE 2>/dev/null \
  || iptables -t nat -A POSTROUTING -s "${VM_SUBNET}" -o "${WAN_IFACE}" -j MASQUERADE

iptables -C FORWARD -i "${BRIDGE}" -o "${WAN_IFACE}" -j ACCEPT 2>/dev/null \
  || iptables -A FORWARD -i "${BRIDGE}" -o "${WAN_IFACE}" -j ACCEPT

iptables -C FORWARD -i "${WAN_IFACE}" -o "${BRIDGE}" \
  -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT 2>/dev/null \
  || iptables -A FORWARD -i "${WAN_IFACE}" -o "${BRIDGE}" \
       -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT

: > "${STATE_DIR}/lan-block-v2"
echo "Done. Bridge '${BRIDGE}' + taps ${TAP_PREFIX}0..${TAP_PREFIX}$(( TAP_POOL_SIZE - 1 )) ready (owner: ${TAP_USER})."
echo "LAN access blocked; public IPv4 internet and host services on ${BRIDGE_IP} remain available."
echo "Host emulator adbd is also allowed at 172.17.0.1:5555 (TCP only)."
echo "You can now run up to ${TAP_POOL_SIZE} VMs concurrently."
echo "Tear down later with: sudo ./teardown-net.sh"
