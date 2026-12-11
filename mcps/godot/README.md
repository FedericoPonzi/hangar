# Godot MCP

Runs Godot and its MCP server (`godot-mcp` behind `supergateway`) on the host.
The agent reaches it at `http://host.docker.internal:4873/mcp` from either
sandbox. Follow the guide for your sandbox:

- [v1-docker](v1-docker/README.md)
- [v2-vmm](v2-vmm/README.md), which also opens the host firewall on the VM bridge

Host prerequisites: Node.js >= 18 with npm, and Godot.

## Switching sandboxes

Both installers write the same `godot` entry to
`~/dev/copilot_config/mcp-config.json` (change with `HOST_COPILOT_HOME`), and
both servers use port 4873. To switch, stop the running server, rerun the other
installer, start its server, and start a new agent session.
