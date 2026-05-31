# Godot + Copilot CLI Integration (v2 / Firecracker)

Give the Copilot CLI running **inside the Firecracker microVM** full Godot MCP
access — it can launch the editor, run scenes, check for errors, and manage your
project through the Godot MCP server, which runs on the **host**.

This is the v2 (Firecracker) variant of the v1 Docker integration. The only real
difference: the VM reaches the host over the Firecracker bridge gateway IP
(`172.16.0.1`) instead of `host.docker.internal`.

## Quick Start

```bash
# 1. One-time: install deps and register the MCP server in your Copilot config
./godot/install-mcp.sh

# 2. Bring the wrapper's networking up once (creates the fcbr0 bridge), then start
#    the MCP server on the host (leave it running). Running ./run.sh once also
#    creates the bridge.
sudo ./setup-net.sh
./godot/start-mcp.sh /opt/godot/godot      # or just ./start-mcp.sh if godot is on PATH

# 3. In another terminal, run Copilot on your Godot project
./run.sh ~/dev/my-godot-project
```

Copilot inside the VM now has the Godot MCP tools available.

> `start-mcp.sh` opens the host firewall for tcp/4873 on the `fcbr0` bridge, so the
> bridge must exist first. If you start it before the bridge is up it warns and adds
> no rule — just restart it after `./run.sh` / `sudo ./setup-net.sh`.

## How it works

```
HOST                                   FIRECRACKER microVM
┌────────────────────────────┐        ┌──────────────────────┐
│ Godot Engine               │        │ Copilot CLI          │
│   ▲ stdio (per session)    │        │   │ HTTP client      │
│ godot-mcp                  │        │   ▼                  │
│   ▲ stdio                  │◄───────│ ~/.copilot/          │
│ supergateway (:4873)       │  HTTP  │  mcp-config.json →   │
│   Streamable HTTP, stateful│  over  │  172.16.0.1:4873/mcp │
└────────────────────────────┘ bridge └──────────────────────┘
```

- `install-mcp.sh` installs `godot-mcp` + `supergateway` here and writes a `godot`
  entry into `~/dev/copilot_config/mcp-config.json`. `run.sh` packs that directory
  into the VM's config disk each run, so it appears at `~/.copilot/mcp-config.json`
  inside the guest.
- `start-mcp.sh` runs `supergateway` (stateful Streamable HTTP) wrapping
  `godot-mcp` on the host, and opens the host firewall for tcp/4873 on the
  `fcbr0` bridge (auto-removed on exit). It spawns a fresh stdio child per client,
  so multiple VMs can connect at once.
- The guest connects to the host at the bridge gateway `172.16.0.1:4873`.

## Optional: project instructions

```bash
mkdir -p ~/dev/my-godot-project/.github
cp godot/copilot-instructions.md ~/dev/my-godot-project/.github/copilot-instructions.md
```

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `GODOT_PATH` | `godot` on PATH, else `/opt/godot/godot` | Godot executable (or pass as arg). |
| `MCP_PORT` | `4873` | Streamable HTTP port. |
| `GATEWAY_IP` | `172.16.0.1` | Host IP the VM uses (the `fcbr0` gateway). |
| `BRIDGE` | `fcbr0` | Bridge the firewall rule is scoped to (must match `setup-net.sh`). |
| `HOST_COPILOT_DIR` | `~/dev/copilot_config` | Where `install-mcp.sh` writes the config (must match `run.sh`). |

## Troubleshooting

- **Tools don't appear in Copilot** — check `~/dev/copilot_config/mcp-config.json`
  has a `godot` entry under `mcpServers`; re-run `./install-mcp.sh`. The config is
  read into the VM at boot, so start a fresh `run.sh` after changes.
- **Connection refused from the VM** — make sure `start-mcp.sh` is still running
  and that networking is up (`sudo ./setup-net.sh`, or just run `./run.sh` once).
  Test from the host: `curl -i http://172.16.0.1:4873/mcp` should not be refused.
- **Godot not found** — pass the path: `./start-mcp.sh /opt/godot/godot`.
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
