#!/usr/bin/env bash
# start-mcp.sh — start the Godot MCP server on the HOST, exposed over Streamable
# HTTP so the Copilot CLI running inside the Firecracker microVM can reach it.
#
# The server wraps godot-mcp (stdio) with supergateway in stateful Streamable
# HTTP mode, which spawns a fresh stdio child per client session and supports
# multiple concurrent clients (e.g. several microVMs at once).
#
# Usage (from the repository root):
#   ./mcps/godot/v2-vmm/start-mcp.sh
#   ./mcps/godot/v2-vmm/start-mcp.sh /custom/path/to/godot
#   GODOT_PATH=/custom/path/to/godot ./mcps/godot/v2-vmm/start-mcp.sh
#
# Endpoint: http://<gateway-ip>:4873/mcp  (the VM reaches it as host.docker.internal:4873,
# i.e. the bridge gateway 172.16.0.1)
#
# Unlike the v1 (Docker) version this also opens the host firewall on the
# Firecracker bridge for the MCP port (best-effort, via sudo), mirroring how
# setup-nfs.sh opens NFS, and removes that rule again on exit.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUPERGATEWAY="${SCRIPT_DIR}/node_modules/.bin/supergateway"
GODOT_MCP="${SCRIPT_DIR}/node_modules/.bin/godot-mcp"

if [ ! -x "${SUPERGATEWAY}" ] || [ ! -x "${GODOT_MCP}" ]; then
  echo "Error: dependencies not found. Run ${SCRIPT_DIR}/install-mcp.sh first."
  exit 1
fi

GODOT_PATH="${1:-${GODOT_PATH:-}}"
if [ -z "${GODOT_PATH}" ]; then
  GODOT_PATH=$(command -v godot 2>/dev/null || true)
fi
if [ -z "${GODOT_PATH}" ] && [ -x /opt/godot/godot ]; then
  GODOT_PATH=/opt/godot/godot
fi
if [ -z "${GODOT_PATH}" ] || [ ! -x "${GODOT_PATH}" ]; then
  echo "Error: Godot executable not found or not executable."
  echo "Pass the path as an argument or set GODOT_PATH:"
  echo "  ${SCRIPT_DIR}/start-mcp.sh /opt/godot/godot"
  exit 1
fi

PORT="${MCP_PORT:-4873}"
BRIDGE="${BRIDGE:-fcbr0}"
VM_SUBNET="${VM_SUBNET:-172.16.0.0/24}"

# Open the host firewall for the MCP port, but ONLY on the VM bridge and ONLY
# from the VM subnet, so nothing off-bridge can reach the server. Best-effort:
# if iptables/sudo aren't available we continue (many desktops default-ACCEPT
# INPUT anyway). The rule is removed again on exit.
FW_ADDED=""
if ! command -v iptables >/dev/null 2>&1; then
  echo "Note: iptables not found — not touching the host firewall."
elif ! ip link show "${BRIDGE}" >/dev/null 2>&1; then
  echo "Warning: bridge '${BRIDGE}' is not up yet, so no firewall rule was added."
  echo "         If the VM can't reach the MCP server, run the wrapper once first"
  echo "         (from the repository root: sudo ./v2-vmm/setup-net.sh) then restart this script."
else
  if ! sudo iptables -C INPUT -i "${BRIDGE}" -s "${VM_SUBNET}" -p tcp --dport "${PORT}" -j ACCEPT 2>/dev/null; then
    if sudo iptables -I INPUT 1 -i "${BRIDGE}" -s "${VM_SUBNET}" -p tcp --dport "${PORT}" -j ACCEPT 2>/dev/null; then
      FW_ADDED=1
    fi
  fi
fi
cleanup_fw() {
  [ -n "${FW_ADDED}" ] || return 0
  sudo iptables -D INPUT -i "${BRIDGE}" -s "${VM_SUBNET}" -p tcp --dport "${PORT}" -j ACCEPT 2>/dev/null || true
}
SG_PID=""
cleanup() {
  if [ -n "${SG_PID}" ]; then
    kill "${SG_PID}" 2>/dev/null || true
    wait "${SG_PID}" 2>/dev/null || true
  fi
  cleanup_fw
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

echo "Starting Godot MCP server..."
echo "  Godot:    ${GODOT_PATH}"
echo "  Endpoint: http://${GATEWAY_IP:-172.16.0.1}:${PORT}/mcp  (VM-facing)"
[ -n "${FW_ADDED}" ] && echo "  Firewall: opened tcp/${PORT} on ${BRIDGE} for ${VM_SUBNET} (auto-removed on exit)"
echo
echo "Note: this does NOT open Godot. Copilot launches it on demand"
echo "via the launch_editor / run_project MCP tools."
echo
echo "Press Ctrl+C to stop."

export GODOT_PATH

# Bind to all interfaces (default) so the VM can reach it on the bridge IP.
# Run in the background + wait so the EXIT trap can tidy up the firewall rule
# (an exec would replace this shell and skip the trap).
"${SUPERGATEWAY}" \
  --stdio "${GODOT_MCP}" \
  --outputTransport streamableHttp \
  --stateful \
  --port "${PORT}" &
SG_PID=$!
wait "${SG_PID}"
