# Copilot CLI in Docker

A containerized [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/cli-getting-started) environment. Authenticate once inside the container and the credentials persist across runs — no GitHub login needed on the host.

## What's Inside

- **Node.js 20** (slim) with `@github/copilot` installed globally
- **GitHub CLI** (`gh`) for authentication
- **Git** for version control
- **Clipboard bridge support** for safer copy-out from the container
- Runs as a **non-root user** with UID/GID mapped to your host user, so files created in mounted directories have correct ownership

## Quick Start

### 1. Build the image

```bash
./build.sh                         # latest copilot version
./build.sh 1.2.3                   # specific version
```

Re-run `build.sh` at any time to update Copilot CLI and other packages to the latest versions.

### 2. Authenticate (first time only)

```bash
./run.sh ~/my-project copilot auth login --device
```

Follow the device-flow prompts. Credentials are saved to host-side volumes and reused on future runs.

### 3. Use Copilot

```bash
./run.sh ~/my-project
./run.sh ~/my-project copilot suggest "write a bash script that finds large files"
```

If you omit the command, it defaults to:

```bash
copilot --banner
```

Without arguments, it uses the current directory:

```bash
./run.sh
```

### 4. (Optional) Create a shell alias

Add to your `~/.bashrc` or `~/.bash_aliases`:

```bash
alias copilot-wrapper='/absolute/path/to/run.sh'
```

Then reload with `source ~/.bashrc`. Now you can run from any directory:

```bash
copilot-wrapper                        # uses current directory
copilot-wrapper ~/my-project           # uses specific directory
```

## How It Works

`run.sh` starts a container with two bind-mounts:

| Host path | Container path | Purpose |
|-----------|---------------|---------|
| Your project directory | `/work/<project-folder>` | Working directory |
| `~/dev/copilot_config` | `/home/appuser/.copilot` | Copilot CLI auth & config |

On startup, the entrypoint remaps the container user's UID/GID to match yours (`id -u` / `id -g`), so all files written to mounted volumes have correct ownership on the host.

`run.sh` also starts or reuses a shared one-way clipboard bridge on the host when clipboard support is available, so Copilot can copy text out without direct clipboard read access. The bridge automatically exits when all containers stop.

## Configuration

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `HOST_COPILOT_HOME` | `~/dev/copilot_config` | Host directory for Copilot CLI auth & config |
| `COPILOT_VERSION` | `latest` | Copilot CLI version to install at build time |

### Examples

```bash
# Build with a specific copilot version
COPILOT_VERSION=1.0.5 ./build.sh

# Use custom config directory
HOST_COPILOT_HOME=~/my-copilot-config \
  ./run.sh ~/project

# Clipboard copy uses the built-in safe bridge automatically
./run.sh ~/project

# Pass extra commands
./run.sh ~/project bash   # drop into a shell
```

## Files

| File | Description |
|------|-------------|
| `Dockerfile` | Image definition: Node.js + gh + Copilot CLI |
| `entrypoint.sh` | UID/GID remapping, then drops to non-root user  |
| `build.sh` | `docker build` wrapper |
| `run.sh` | `docker run` wrapper with proper mounts |
| `docker.sh` | Optional: installs Docker Engine on Ubuntu |

## Godot Integration

Use Copilot CLI with Godot projects via the [Godot MCP server](https://github.com/Coding-Solo/godot-mcp). Copilot can launch the editor, run scenes, capture errors, and manage your project.

See [`godot/README.md`](godot/README.md) for full setup instructions. Quick version:

```bash
# One-time: install MCP deps and register the godot server with Copilot
./godot/install-mcp.sh

# Start the MCP server on the host (leave running)
./godot/start-mcp.sh    # defaults to /opt/godot/godot

# Run Copilot with your Godot project
./run.sh ~/dev/my-godot-project
```

## Troubleshooting

**"Permission denied" or root-owned files**
Make sure you're using `./run.sh` (which passes `PUID`/`PGID`). If you ran without it, fix ownership: `sudo chown -R $(id -u):$(id -g) ~/dev/copilot_config`

**Need to re-authenticate every time**
The Copilot CLI stores tokens in `~/.copilot/config.json`. Verify `HOST_COPILOT_HOME` points to a persistent directory and that the mount is correct.

**Container user conflicts**
The entrypoint handles UID/GID collisions gracefully. If you still have issues, check `docker run` isn't overriding the entrypoint.

**Clipboard copy does nothing**
Rebuild the image after pulling changes with `./build.sh`.

Copilot CLI bundles a native clipboard addon (`@teddyzhu/clipboard`) that talks to X11/Wayland directly. The image replaces that addon with a small JS shim so writes are forwarded to the host through the safe bridge FIFO instead. If copy stops working after a Copilot CLI upgrade, rebuild the image so the shim is reapplied.

The bridge uses a single shared host listener that automatically exits when all containers stop. It only works if the host has a clipboard utility available: `wl-copy` on Wayland, `xclip` on X11, or `pbcopy` on macOS. If you're in a headless or remote shell, use your terminal's normal copy shortcut instead.
