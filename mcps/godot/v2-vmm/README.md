# Godot MCP for v2-vmm

Lets Copilot in the microVM launch the Godot editor, run scenes, read debug
output and edit scenes through a Godot MCP server on the host.

## Setup

Install Node.js >= 18 with npm and Godot on the host, and set up
[v2-vmm](../../../v2-vmm/README.md). From the repository root:

```bash
./mcps/godot/v2-vmm/install-mcp.sh     # once: install deps, register the server with Copilot
sudo ./v2-vmm/setup-net.sh             # create the VM bridge, unless run.sh has already
./mcps/godot/v2-vmm/start-mcp.sh       # leave running; uses `godot` on PATH, else /opt/godot/godot
./v2-vmm/run.sh ~/dev/my-godot-project # in another terminal
```

`start-mcp.sh` opens TCP 4873 in the host firewall, only on the `fcbr0` bridge
and only from the VM subnet, and removes the rule on exit. If the bridge isn't
up yet it warns and adds no rule; restart it once the bridge exists.

```text
HOST                                   MICROVM
godot-mcp ◄─stdio─ supergateway:4873 ◄──HTTP── Copilot (host.docker.internal:4873/mcp)
                                       (fcbr0 bridge; resolves to 172.16.0.1)
```

`supergateway` starts a `godot-mcp` per client session, so several VMs can
connect at once. The config is in `~/dev/copilot_config/mcp-config.json`, which
the VM sees as `~/.copilot/mcp-config.json`.

Optionally copy the GDScript conventions into your project:

```bash
mkdir -p ~/dev/my-godot-project/.github
cp mcps/godot/v2-vmm/copilot-instructions.md ~/dev/my-godot-project/.github/
```

## Settings

| Variable | Default | |
|----------|---------|-|
| `GODOT_PATH` | `godot` on PATH, else `/opt/godot/godot` | Godot executable (or pass it as an argument) |
| `MCP_PORT` | `4873` | Server port |
| `MCP_HOST` | `host.docker.internal` | Host name the installer registers |
| `BRIDGE` | `fcbr0` | Bridge the firewall rule applies to (must match `setup-net.sh`) |
| `HOST_COPILOT_HOME` | `~/dev/copilot_config` | Config the installer writes to (must match `run.sh`) |

## Troubleshooting

- **Tools don't show up:** check that `~/dev/copilot_config/mcp-config.json`
  has a `godot` entry under `mcpServers`; rerun `install-mcp.sh`, then start a
  new Copilot session.
- **Connection refused from the VM:** make sure `start-mcp.sh` is still running
  and the bridge is up. From the host, `curl -i http://172.16.0.1:4873/mcp`
  should not be refused.
- **Godot not found:** pass the path, e.g. `./mcps/godot/v2-vmm/start-mcp.sh /opt/godot/godot`.
- **Leftover firewall rule after a hard kill:**
  `sudo iptables -D INPUT -i fcbr0 -s 172.16.0.0/24 -p tcp --dport 4873 -j ACCEPT`
