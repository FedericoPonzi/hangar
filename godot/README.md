# Godot + Copilot CLI Integration

Use the containerized Copilot CLI to work on Godot projects with full MCP
integration — Copilot can launch the editor, run scenes, check for errors,
and manage your project through the Godot MCP server.

## Architecture

```
HOST                                   CONTAINER
┌────────────────────────────┐        ┌──────────────────────┐
│ Godot Engine               │        │ Copilot CLI          │
│   ▲                        │        │   │                  │
│   │ stdio                  │        │   │ SSE client       │
│ godot-mcp server           │        │   ▼                  │
│   ▲                        │        │ mcp-config.json      │
│   │ stdio                  │◄───────│  → host.docker.      │
│ supergateway (:4873)       │  HTTP  │    internal:4873     │
│   SSE endpoint             │        │                      │
└────────────────────────────┘        └──────────────────────┘
```

`godot-mcp` talks to Godot via stdio. `supergateway` wraps it as an SSE
endpoint. Copilot CLI in the container connects to it over the Docker
network.

## Quick Start

### 1. Install MCP tools on the host

```bash
./godot/install-mcp.sh
```

This installs `godot-mcp` and `supergateway` globally via npm.

### 2. Start the MCP server on the host

```bash
./godot/start-mcp.sh /opt/godot/godot
```

Leave this running. The SSE endpoint is at `http://localhost:4873/sse`.

### 3. Copy the MCP config to your Copilot config directory

```bash
cp godot/mcp-config.json ~/dev/copilot_config/mcp-config.json
```

This tells Copilot CLI (inside the container) where to find the Godot MCP
server.

### 4. Run Copilot with your Godot project

```bash
./run.sh fponzi-copilot ~/dev/my-project
```

Copilot can now use Godot MCP tools: launch the editor, run projects,
capture debug output, create scenes, add nodes, and more.

## Optional: Copilot Instructions

Copy the instructions template into your Godot project for better
GDScript suggestions:

```bash
mkdir -p ~/dev/my-project/.github
cp godot/copilot-instructions.md ~/dev/my-project/.github/copilot-instructions.md
```

## Files

| File | Description |
|------|-------------|
| `install-mcp.sh` | Installs `godot-mcp` + `supergateway` on the host |
| `start-mcp.sh` | Starts MCP server with SSE transport |
| `mcp-config.json` | Copilot CLI MCP config (copy to `~/dev/copilot_config/`) |
| `copilot-instructions.md` | GDScript coding conventions template |

## Available MCP Tools

Once connected, Copilot has access to these Godot tools:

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
| `GODOT_PATH` | auto-detect | Path to Godot executable |
| `MCP_PORT` | `4873` | Port for the SSE endpoint |

## Troubleshooting

**"Connection refused" from Copilot**
Make sure `start-mcp.sh` is running on the host and the port matches
`mcp-config.json`.

**Godot not found**
Pass the Godot path explicitly: `./start-mcp.sh /opt/godot/godot`

**MCP tools not showing up in Copilot**
Verify `mcp-config.json` is in `~/dev/copilot_config/` (or wherever
`HOST_COPILOT_HOME` points). Restart the Copilot session.
