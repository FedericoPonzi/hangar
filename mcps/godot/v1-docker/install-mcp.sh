#!/usr/bin/env bash
# Install the Godot MCP server and supergateway on the HOST and register
# the Godot MCP server in your Copilot CLI config.
# Run this once on your host machine.
#
# Prerequisites: Node.js >= 18 and npm
#
# Usage (from the repository root):
#   ./mcps/godot/v1-docker/install-mcp.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

if [ ! -f package.json ]; then
  npm init -y --silent >/dev/null 2>&1
fi

echo "Installing godot-mcp and supergateway in ${SCRIPT_DIR}..."
npm install --silent godot-mcp supergateway

HOST_COPILOT_HOME="${HOST_COPILOT_HOME:-${HOME}/dev/copilot_config}"
CONFIG_FILE="${HOST_COPILOT_HOME}/mcp-config.json"
mkdir -p "${HOST_COPILOT_HOME}"

echo "Registering godot MCP server in ${CONFIG_FILE}..."
node -e '
const fs = require("fs");
const path = process.argv[1];
let cfg = { mcpServers: {} };
if (fs.existsSync(path)) {
  try { cfg = JSON.parse(fs.readFileSync(path, "utf8")); } catch (e) {}
  cfg.mcpServers = cfg.mcpServers || {};
}
cfg.mcpServers.godot = {
  type: "http",
  url: "http://host.docker.internal:4873/mcp"
};
fs.writeFileSync(path, JSON.stringify(cfg, null, 2) + "\n");
' "${CONFIG_FILE}"

echo "Done. From the repository root: ./mcps/godot/v1-docker/start-mcp.sh /path/to/godot"
