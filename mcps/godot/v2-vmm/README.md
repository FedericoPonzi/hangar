# Godot + Copilot CLI Integration (v2 / Firecracker)

Give the Copilot CLI running **inside the Firecracker microVM** full Godot MCP
access — it can launch the editor, run scenes, check for errors, and manage your
project through the Godot MCP server, which runs on the **host**.

This is the v2 (Firecracker) variant of the v1 Docker integration. The VM resolves
`host.docker.internal` to the Firecracker bridge gateway (`172.16.0.1`), so the
registered URL is the same as v1's; the difference is that `start-mcp.sh` also opens
the host firewall on the bridge.

## Quick Start

All commands below run from the repository root. Install Node.js >= 18 with npm
and Godot on the host, and check the [v2 requirements](../../../v2-vmm/README.md)
first. See the [Godot overview](../README.md) before switching runtime variants.

```bash
# 1. One-time: install deps and register the MCP server in your Copilot config
./mcps/godot/v2-vmm/install-mcp.sh

# 2. Bring the wrapper's networking up once (creates the fcbr0 bridge), then start
#    the MCP server on the host (leave it running). Running ./v2-vmm/run.sh once also
#    creates the bridge.
sudo ./v2-vmm/setup-net.sh
./mcps/godot/v2-vmm/start-mcp.sh /opt/godot/godot  # omit the argument if godot is on PATH

# 3. In another terminal, run Copilot on your Godot project
./v2-vmm/run.sh ~/dev/my-godot-project
```

Copilot inside the VM now has the Godot MCP tools available.

> The v2 `start-mcp.sh` opens the host firewall for tcp/4873 on the `fcbr0` bridge, so the
> bridge must exist first. If you start it before the bridge is up it warns and adds
> no rule — just restart it after `./v2-vmm/run.sh` / `sudo ./v2-vmm/setup-net.sh`.

## How it works

```
HOST                                   FIRECRACKER microVM
┌────────────────────────────┐        ┌──────────────────────┐
│ Godot Engine               │        │ Copilot CLI          │
│   ▲ stdio (per session)    │        │   │ HTTP client      │
│ godot-mcp                  │        │   ▼                  │
│   ▲ stdio                  │◄───────│ ~/.copilot/          │
│ supergateway (:4873)       │  HTTP  │  mcp-config.json →   │
│   Streamable HTTP, stateful│  over  │  host.docker.internal│
└────────────────────────────┘ bridge └──────────────────────┘
```

- `install-mcp.sh` installs `godot-mcp` + `supergateway` here and writes a `godot`
  entry into `~/dev/copilot_config/mcp-config.json`. `run.sh` live-mounts that
  directory at `~/.copilot` in the VM, so it appears at `~/.copilot/mcp-config.json`
  inside the guest.
- `start-mcp.sh` runs `supergateway` (stateful Streamable HTTP) wrapping
  `godot-mcp` on the host, and opens the host firewall for tcp/4873 on the
  `fcbr0` bridge (auto-removed on exit). It spawns a fresh stdio child per client,
  so multiple VMs can connect at once.
- The guest connects to `host.docker.internal:4873`, which its `/etc/hosts` maps
  to the bridge gateway `172.16.0.1`.

## Optional: project instructions

```bash
mkdir -p ~/dev/my-godot-project/.github
cp mcps/godot/v2-vmm/copilot-instructions.md ~/dev/my-godot-project/.github/copilot-instructions.md
```

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `GODOT_PATH` | `godot` on PATH, else `/opt/godot/godot` | Godot executable (or pass as arg). |
| `MCP_PORT` | `4873` | Streamable HTTP port. |
| `MCP_HOST` | `host.docker.internal` | Host name `install-mcp.sh` registers (the VM maps it to the `fcbr0` gateway). |
| `BRIDGE` | `fcbr0` | Bridge the firewall rule is scoped to (must match `setup-net.sh`). |
| `HOST_COPILOT_HOME` | `~/dev/copilot_config` | Where `install-mcp.sh` writes the config (must match `run.sh`). |

## Troubleshooting

- **Tools don't appear in Copilot** — check `~/dev/copilot_config/mcp-config.json`
  has a `godot` entry under `mcpServers`; re-run
  `./mcps/godot/v2-vmm/install-mcp.sh`. The config is read into the VM at boot,
  so start a fresh `./v2-vmm/run.sh` after changes.
- **Connection refused from the VM** — make sure `start-mcp.sh` is still running
  and that networking is up (`sudo ./v2-vmm/setup-net.sh`, or just run
  `./v2-vmm/run.sh` once).
  Test from the host: `curl -i http://172.16.0.1:4873/mcp` should not be refused.
- **Godot not found** — pass the path: `./mcps/godot/v2-vmm/start-mcp.sh /opt/godot/godot`.
- **Stale firewall rule** — `start-mcp.sh` removes its rule on exit, but a hard
  kill can leave it. Remove manually with:
  `sudo iptables -D INPUT -i fcbr0 -s 172.16.0.0/24 -p tcp --dport 4873 -j ACCEPT`

## Files

| File | Description |
|------|-------------|
| `install-mcp.sh` | Installs deps and registers the `godot` MCP server in your Copilot config. |
| `start-mcp.sh` | Runs the MCP server on the host (Streamable HTTP, stateful) + opens the bridge firewall. |
| `mcp-config.json` | Reference MCP config (the gateway-IP URL `install-mcp.sh` writes). |
| `copilot-instructions.md` | GDScript coding-conventions template. |
