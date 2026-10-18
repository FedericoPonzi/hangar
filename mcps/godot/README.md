# Godot MCP integration

Run Godot and its MCP server on the host while Copilot runs in Docker or a
Firecracker microVM. Both variants use `godot-mcp` through `supergateway` and reach
it as `host.docker.internal`; v2 adds bridge-specific firewall handling.

Host prerequisites: Node.js >= 18 with npm, an installed Godot executable, and
the prerequisites for your chosen wrapper.

| Wrapper | Setup instructions | Default endpoint from the agent |
|---------|--------------------|---------------------------------|
| [Docker](../../v1-docker/README.md) | [v1 Docker integration](v1-docker/README.md) | `http://host.docker.internal:4873/mcp` |
| [Firecracker](../../v2-vmm/README.md) | [v2 VMM integration](v2-vmm/README.md) | `http://host.docker.internal:4873/mcp` |

Each variant keeps its own install/start scripts, npm dependencies, and
configuration example. The networking differences stay explicit rather than
being hidden behind a shared launcher.

## Switching variants

Both installers default to `~/dev/copilot_config/mcp-config.json` and register the
same `godot` server key. Running one installer replaces that entry's endpoint;
it does not configure both endpoints simultaneously. Re-run the matching
installer when switching wrappers, then start a fresh agent session.

To keep configurations separate, use `HOST_COPILOT_HOME` (or `AGENT_CONFIG_DIR`)
consistently in both the installer and wrapper commands; v1 and v2 use the same names.
Both servers default to port 4873, so stop the existing server before starting
the other variant.
