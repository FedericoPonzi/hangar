#!/usr/bin/env bash
# Start the Godot MCP server on the HOST, exposed over Streamable HTTP so
# the containerized Copilot CLI can reach it.
#
# The server wraps godot-mcp (stdio) with supergateway running in stateful
# Streamable HTTP mode, which spawns a fresh stdio child per client session
# and supports multiple concurrent clients (e.g., two Copilot containers).
#
# Usage (from the repository root):
#   ./mcps/godot/v1-docker/start-mcp.sh
#   ./mcps/godot/v1-docker/start-mcp.sh /custom/path/to/godot
#   GODOT_PATH=/custom/path/to/godot ./mcps/godot/v1-docker/start-mcp.sh
#
# Endpoint: http://localhost:4873/mcp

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

echo "Starting Godot MCP server..."
echo "  Godot:    ${GODOT_PATH}"
echo "  Endpoint: http://localhost:${PORT}/mcp"
echo
echo "Note: this does NOT open Godot. Copilot launches it on demand"
echo "via the launch_editor / run_project MCP tools."
echo
echo "Press Ctrl+C to stop."

export GODOT_PATH

exec "${SUPERGATEWAY}" \
  --stdio "${GODOT_MCP}" \
  --outputTransport streamableHttp \
  --stateful \
  --port "${PORT}"
