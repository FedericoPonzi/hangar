#!/usr/bin/env bash
# Start the Godot MCP server on the HOST, exposed over SSE so the
# containerized Copilot CLI can reach it.
#
# The server wraps godot-mcp (stdio) with supergateway to expose an
# SSE endpoint on port 4873.
#
# Usage:
#   ./start-mcp.sh                              # auto-detect godot
#   ./start-mcp.sh /opt/godot/godot             # explicit path
#   GODOT_PATH=/opt/godot/godot ./start-mcp.sh  # via env var
#
# The SSE endpoint will be available at http://localhost:4873/sse

set -euo pipefail

GODOT_PATH="${1:-${GODOT_PATH:-}}"

if [ -z "${GODOT_PATH}" ]; then
  GODOT_PATH=$(command -v godot 2>/dev/null || true)
  if [ -z "${GODOT_PATH}" ]; then
    echo "Error: Godot executable not found."
    echo "Provide the path as an argument or set GODOT_PATH."
    echo "  ./start-mcp.sh /opt/godot/godot"
    exit 1
  fi
fi

if [ ! -x "${GODOT_PATH}" ]; then
  echo "Error: ${GODOT_PATH} is not executable or does not exist."
  exit 1
fi

PORT="${MCP_PORT:-4873}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NPX="${SCRIPT_DIR}/node_modules/.bin/npx"
SUPERGATEWAY="${SCRIPT_DIR}/node_modules/.bin/supergateway"
GODOT_MCP="${SCRIPT_DIR}/node_modules/.bin/godot-mcp"

if [ ! -x "${SUPERGATEWAY}" ] || [ ! -x "${GODOT_MCP}" ]; then
  echo "Error: Dependencies not found. Run ./install-mcp.sh first."
  exit 1
fi

echo "Starting Godot MCP server..."
echo "  Godot:    ${GODOT_PATH}"
echo "  SSE port: ${PORT}"
echo "  Endpoint: http://localhost:${PORT}/sse"
echo
echo "Press Ctrl+C to stop."

export GODOT_PATH

exec "${SUPERGATEWAY}" \
  --stdio "${GODOT_MCP}" \
  --port "${PORT}" \
  --baseUrl "http://localhost:${PORT}"
