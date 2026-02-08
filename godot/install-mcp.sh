#!/usr/bin/env bash
# Install the Godot MCP server and supergateway (stdio→SSE proxy) on the HOST.
# Run this once on your host machine (not inside the container).
# Dependencies are installed locally in this folder (godot/node_modules).
#
# Prerequisites: Node.js >= 18 and npm
#
# Usage:
#   ./install-mcp.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

# Initialize package.json if it doesn't exist
if [ ! -f package.json ]; then
  npm init -y --silent >/dev/null 2>&1
fi

echo "Installing godot-mcp and supergateway locally in ${SCRIPT_DIR}..."
npm install godot-mcp supergateway

echo
echo "Done. Installed in ${SCRIPT_DIR}/node_modules/"
echo "  - godot-mcp     (Godot MCP server, stdio transport)"
echo "  - supergateway  (stdio → SSE bridge for remote access)"
echo
echo "Next: run ./start-mcp.sh to start the MCP server."
