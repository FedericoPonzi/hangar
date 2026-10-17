#!/usr/bin/env bash
# install-mcp.sh — install the Godot MCP server + supergateway on the HOST and
# register the Godot MCP server in your Copilot CLI config so the microVM's
# Copilot picks it up. Run this once on your host machine.
#
# Prerequisites: Node.js >= 18 and npm
#
# Usage (from the repository root):
#   ./mcps/godot/v2-vmm/install-mcp.sh
#
# The VM reaches the host over the Firecracker bridge gateway IP (default
# 172.16.0.1), so the registered URL points there — NOT host.docker.internal
# (that's the v1/Docker form). Override the IP/port with GATEWAY_IP / MCP_PORT.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

if [ ! -f package.json ]; then
  npm init -y --silent >/dev/null 2>&1
fi

echo "Installing godot-mcp and supergateway in ${SCRIPT_DIR}..."
npm install --silent godot-mcp supergateway

# Where run.sh reads the Copilot config from (it packs this dir into the VM's
# config disk each run). MUST match run.sh's HOST_COPILOT_DIR / CONFIG_DIR.
HOST_COPILOT_HOME="${HOST_COPILOT_DIR:-${HOME}/dev/copilot_config}"
GATEWAY_IP="${GATEWAY_IP:-172.16.0.1}"
MCP_PORT="${MCP_PORT:-4873}"
MCP_URL="http://${GATEWAY_IP}:${MCP_PORT}/mcp"
CONFIG_FILE="${HOST_COPILOT_HOME}/mcp-config.json"
mkdir -p "${HOST_COPILOT_HOME}"

echo "Registering godot MCP server (${MCP_URL}) in ${CONFIG_FILE}..."
node -e '
const fs = require("fs");
const path = process.argv[1];
const url = process.argv[2];
let cfg = { mcpServers: {} };
if (fs.existsSync(path)) {
  try { cfg = JSON.parse(fs.readFileSync(path, "utf8")); } catch (e) {}
  cfg.mcpServers = cfg.mcpServers || {};
}
cfg.mcpServers.godot = { type: "http", url };
fs.writeFileSync(path, JSON.stringify(cfg, null, 2) + "\n");
' "${CONFIG_FILE}" "${MCP_URL}"

echo "Done. From the repository root: ./mcps/godot/v2-vmm/start-mcp.sh /path/to/godot"
echo "Then run ./v2-vmm/run.sh /path/to/project in another terminal."
