# Godot MCP for v1-docker

Lets Copilot in the container launch the Godot editor, run scenes, read debug
output and edit scenes through a Godot MCP server on the host.

## Setup

Install Node.js >= 18 with npm and Godot on the host, and set up
[v1-docker](../../../v1-docker/README.md). From the repository root:

```bash
./mcps/godot/v1-docker/install-mcp.sh     # once: install deps, register the server with Copilot
./mcps/godot/v1-docker/start-mcp.sh       # leave running; uses `godot` on PATH, else /opt/godot/godot
./v1-docker/run.sh ~/dev/my-godot-project # in another terminal
```

`start-mcp.sh` doesn't open Godot; Copilot launches it when needed. Pass a
different Godot path as its argument or via `GODOT_PATH`.

```text
HOST                                   CONTAINER
godot-mcp ◄─stdio─ supergateway:4873 ◄──HTTP── Copilot (host.docker.internal:4873/mcp)
```

`supergateway` starts a `godot-mcp` per client session, so several containers
can connect at once.

Optionally copy the GDScript conventions into your project:

```bash
mkdir -p ~/dev/my-godot-project/.github
cp mcps/godot/v1-docker/copilot-instructions.md ~/dev/my-godot-project/.github/
```

## Tools

`launch_editor`, `run_project`, `get_debug_output`, `stop_project`,
`get_godot_version`, `list_projects`, `get_project_info`, `create_scene`,
`add_node`, `load_sprite`, `save_scene`.

## Settings

| Variable | Default | |
|----------|---------|-|
| `GODOT_PATH` | `godot` on PATH, else `/opt/godot/godot` | Godot executable |
| `MCP_PORT` | `4873` | Server port |
| `HOST_COPILOT_HOME` | `~/dev/copilot_config` | Config the installer writes to |

## Troubleshooting

- **Tools don't show up:** check that `~/dev/copilot_config/mcp-config.json`
  has a `godot` entry under `mcpServers`; rerun `install-mcp.sh`, then start a
  new Copilot session.
- **Connection refused:** make sure `start-mcp.sh` is still running. From the
  host, `curl -i -X POST http://localhost:4873/mcp -H 'Accept: application/json, text/event-stream' -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"x","version":"1"}}}'`
  should respond.
- **Godot not found:** pass the path, e.g. `./mcps/godot/v1-docker/start-mcp.sh /opt/godot/godot`.
