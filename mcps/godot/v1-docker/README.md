# Godot + Copilot CLI Integration (v1 / Docker)

Use the containerized Copilot CLI to work on Godot projects with full MCP
integration — Copilot can launch the editor, run scenes, check for errors,
and manage your project through the Godot MCP server.

## Quick Start

All commands below run from the repository root. Install Node.js >= 18 with npm
and Godot on the host, and complete the [Docker setup](../../../v1-docker/README.md)
first. See the [Godot overview](../README.md) before switching runtime variants.

```bash
# 1. One-time setup: install deps and register the MCP server with Copilot
./mcps/godot/v1-docker/install-mcp.sh

# 2. Start the MCP server (leave running while you use Copilot)
./mcps/godot/v1-docker/start-mcp.sh       # defaults to /opt/godot/godot (or `godot` on PATH)
# ./mcps/godot/v1-docker/start-mcp.sh /custom/path
# Note: this does NOT open Godot. Copilot launches it on demand via the
# `launch_editor` / `run_project` MCP tools.

# 3. In another terminal, run Copilot with your Godot project
./v1-docker/run.sh ~/dev/my-godot-project
```

That's it. Copilot now has the Godot MCP tools available.

## Architecture

```
HOST                                   CONTAINER
┌────────────────────────────┐        ┌──────────────────────┐
│ Godot Engine               │        │ Copilot CLI          │
│   ▲                        │        │   │                  │
│   │ stdio (per session)    │        │   │ HTTP client      │
│ godot-mcp                  │        │   ▼                  │
│   ▲                        │        │ mcp-config.json      │
│   │ stdio                  │◄───────│  → host.docker.      │
│ supergateway (:4873)       │  HTTP  │    internal:4873/mcp │
│   Streamable HTTP, stateful│        │                      │
└────────────────────────────┘        └──────────────────────┘
```

`supergateway` runs in stateful Streamable HTTP mode and spawns a fresh
`godot-mcp` stdio child per client session, so multiple Copilot containers
can connect concurrently.

## Optional: Copilot Instructions

Copy the GDScript style template into your project for better suggestions:

```bash
mkdir -p ~/dev/my-godot-project/.github
cp mcps/godot/v1-docker/copilot-instructions.md ~/dev/my-godot-project/.github/copilot-instructions.md
```

## Files

| File | Description |
|------|-------------|
| `install-mcp.sh` | Installs deps and registers the `godot` MCP server in `~/dev/copilot_config/mcp-config.json` |
| `start-mcp.sh` | Starts the MCP server on the host (Streamable HTTP, stateful) |
| `mcp-config.json` | Reference MCP config (auto-merged by `install-mcp.sh`) |
| `copilot-instructions.md` | GDScript coding conventions template |

## Available MCP Tools

Once connected, Copilot has access to:

- **launch_editor** — Open the Godot editor for a project
- **run_project** — Execute a project in debug mode
- **get_debug_output** — Capture console output and errors
- **stop_project** — Stop a running project
- **get_godot_version** — Check installed Godot version
- **list_projects** — Find Godot projects in a directory
- **get_project_info** — Analyze project structure
- **create_scene** — Create new scenes
- **add_node** — Add nodes to scenes
- **load_sprite** — Load textures into Sprite2D nodes
- **save_scene** — Save scenes

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `GODOT_PATH` | `/opt/godot/godot` (or `godot` on PATH) | Path to Godot executable |
| `MCP_PORT` | `4873` | Port for the Streamable HTTP endpoint |
| `HOST_COPILOT_HOME` | `~/dev/copilot_config` | Where `install-mcp.sh` writes the config |

## Troubleshooting

**"Connection refused" from Copilot**
Make sure `start-mcp.sh` is still running on the host. Test from the host:
`curl -i -X POST http://localhost:4873/mcp -H 'Accept: application/json, text/event-stream' -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"x","version":"1"}}}'`

**Godot not found**
Pass the path explicitly: `./mcps/godot/v1-docker/start-mcp.sh /opt/godot/godot`

**MCP tools not showing up in Copilot**
Check that `~/dev/copilot_config/mcp-config.json` contains a `godot` entry
under `mcpServers`. Re-run `./mcps/godot/v1-docker/install-mcp.sh` if not. Restart the Copilot
session after changes.
